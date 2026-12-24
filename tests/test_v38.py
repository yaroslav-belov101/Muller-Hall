"""Refactor contracts, SQL budgets/data minimization and concurrent staff writes."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from threading import Barrier
from unittest.mock import patch

from django.db import DatabaseError, connection, connections
from django.test import Client, TestCase, TransactionTestCase, RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse
from django.utils import timezone

from operations import hall_views, public_views, request_views, request_common, views
from operations.booking import business_date
from operations.hall_data import hall_snapshot_data, hall_version
from operations.models import ChangeLog, GuestRequest, HallOccupancy, HallTable, VenueException, VenueSettings
from operations.public_booking import Availability, Search, first_booking_day
from operations.tests import PLAIN_STATIC, make_user


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", GUEST_MAIL_ENABLED=False)
class ArchitectureTests(TestCase):
    def setUp(self):
        self.now = timezone.make_aware(datetime(2030, 1, 4, 12))
        self.day = business_date(self.now)
        self.table = HallTable.objects.get(label="40")
        self.table.online_service = "table"
        self.table.seats = 4
        self.table.save()

    def book(self, **overrides):
        return GuestRequest.objects.create(**{
            "name": "PRIVATE NAME", "phone": "+79000000000", "service": "table",
            "visit_date": self.day, "visit_time": time(19), "guests": 2, "table": self.table,
            "status": "confirmed", "staff_note": "PRIVATE NOTE", **overrides
        })

    def test_routes_and_legacy_imports_reference_domain_functions(self):
        for name, module, attr in (
            ("home", public_views, "public_home"), ("create_public_request", public_views, "create_public_request"),
            ("request_list", request_views, "request_list"), ("hall_snapshot", hall_views, "hall_snapshot"),
            ("hall_save", hall_views, "hall_save"),
        ):
            with self.subTest(name=name):
                self.assertIs(resolve(reverse(name)).func, getattr(module, attr))
                self.assertIs(getattr(views, attr), getattr(module, attr))
        self.assertIs(views.version_of, request_common.version_of)
        self.assertIs(views.status_url, public_views.status_url)

    def test_first_open_day_bulk_schedule_with_late_exception(self):
        VenueSettings.objects.create(pk=1, weekly=[""]*7, horizon=90)
        reopening = self.day + timedelta(days=60)
        VenueException.objects.create(day=reopening, hours="12:00-20:00")
        with self.assertNumQueries(2):
            self.assertEqual(first_booking_day(self.now), reopening)

    def test_closed_horizon_only_two_queries_and_default_today(self):
        config = VenueSettings.objects.create(pk=1, weekly=[""]*7, horizon=365)
        with self.assertNumQueries(1):
            self.assertEqual(first_booking_day(self.now, config), self.day)
        with self.assertNumQueries(2):
            self.assertEqual(first_booking_day(self.now), self.day)

    def test_exception_closes_a_normally_open_day(self):
        config = VenueSettings.objects.create(pk=1, weekly=["12:00-20:00"]*7, horizon=5)
        VenueException.objects.create(day=self.day, hours="")
        self.assertEqual(first_booking_day(self.now, config), self.day + timedelta(days=1))

    def test_online_availability_reads_no_contact_columns(self):
        HallTable.objects.exclude(pk=self.table.pk).update(online_service="")
        item = self.book(table=None, service="banquet")
        item.extra_tables.add(self.table)
        with CaptureQueriesContext(connection) as queries:
            snapshot = Availability(Search("table", self.day, 2, 120), now=self.now)
            status = snapshot.candidate(datetime.combine(self.day, time(19)))[0]
        self.assertEqual(status, "unavailable")
        self.assertEqual(len(queries), 4)
        selects = [q["sql"] for q in queries if 'FROM "operations_guestrequest"' in q["sql"]]
        self.assertEqual(len(selects), 1)
        for field in ("name", "phone", "staff_note", "comment", "reminder_email"):
            self.assertNotIn(f'"operations_guestrequest"."{field}"', selects[0])

    def test_waiter_snapshot_no_contact_columns_or_per_booking_queries(self):
        waiter = make_user("waiter-v38", "Официант")
        first = self.book()
        req = RequestFactory().get("/staff/hall/snapshot/")
        req.user = waiter
        # Prime permission lookup independently of the measured read model.
        waiter.has_perm("operations.view_halltable")
        with CaptureQueriesContext(connection) as one:
            data = hall_snapshot_data(req, self.day, self.now)
        for offset in range(5):
            guest = self.book(visit_time=time(13+offset))
            guest.extra_tables.add(self.table)
        with CaptureQueriesContext(connection) as many:
            data = hall_snapshot_data(req, self.day, self.now)
        self.assertEqual(len(one), len(many))
        self.assertNotIn("PRIVATE", json.dumps(data))
        selects = [q["sql"] for q in many if 'FROM "operations_guestrequest"' in q["sql"]]
        self.assertEqual(len(selects), 1)
        for field in ("name", "phone", "staff_note", "comment", "reminder_email", "assigned_to_id"):
            self.assertNotIn(f'"operations_guestrequest"."{field}"', selects[0])

    def test_dashboard_totals_use_one_aggregate(self):
        chief = make_user("chief-v38", "Главный администратор")
        self.client.force_login(chief)
        today = business_date()
        self.book(status="new", visit_date=today)
        self.book(status="confirmed", visit_date=today + timedelta(days=2), service="banquet")
        self.book(status="cancelled", visit_date=today)
        self.book(status="new", visit_date=today, is_walkin=True)
        with CaptureQueriesContext(connection) as qs:
            response = self.client.get(reverse("staff_overview"))
        self.assertEqual(response.status_code, 200)
        for key, value in {"new_count": 1, "today_count": 1, "upcoming_count": 2, "banquet_count": 1, "unassigned_count": 2}.items():
            self.assertEqual(response.context[key], value, key)
        aggregate = [q["sql"] for q in qs if '"new_count"' in q["sql"] and '"upcoming_count"' in q["sql"]]
        self.assertEqual(len(aggregate), 1)

    def test_repeat_take_does_not_change_version_or_write_extra_log(self):
        admin = make_user("take-admin-v38", "Администратор")
        self.client.force_login(admin)
        item = self.book(status="new")
        url = reverse("take_request", args=[item.pk])
        self.assertEqual(self.client.post(url).status_code, 302)
        item.refresh_from_db()
        version = item.updated_at
        self.assertEqual(item.assigned_to, admin)
        count = ChangeLog.objects.filter(request=item).count()
        self.assertEqual(self.client.post(url).status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.updated_at, version)
        self.assertEqual(ChangeLog.objects.filter(request=item).count(), count)

    def test_readiness_fails_when_new_mail_schema_is_unavailable(self):
        with patch("operations.health.VisitReminder.objects.filter", side_effect=DatabaseError("private-error")):
            response = self.client.get(reverse("health_ready"))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", GUEST_MAIL_ENABLED=False)
class ConcurrentStaffTests(TransactionTestCase):
    def setUp(self):
        if connection.vendor == "sqlite" and connection.creation.is_in_memory_db(connection.settings_dict["NAME"]):
            self.skipTest("Use file-backed SQLite with MULLER_TEST_DB")
        self.one = make_user("race-chief-a", "Главный администратор")
        self.two = make_user("race-chief-b", "Главный администратор")
        self.table = HallTable.objects.create(label="V38-RACE", x=100, y=100, w=60, h=60, seats=4)
        self.clients = [Client(), Client()]
        self.clients[0].force_login(self.one)
        self.clients[1].force_login(self.two)

    def book(self, **overrides):
        return GuestRequest.objects.create(**{
            "name": "Race guest", "phone": "+79000000000", "service": "table",
            "visit_date": business_date(), "visit_time": time(19), "guests": 2,
            "table": self.table, "status": "confirmed", **overrides,
        })

    def race(self, fn):
        barrier = Barrier(2)
        def run(index):
            try:
                barrier.wait(timeout=10)
                return fn(self.clients[index], index)
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, (0, 1)))

    def test_two_admins_cannot_take_same_request(self):
        item = self.book(status="new")
        url = reverse("take_request", args=[item.pk])
        self.assertEqual(self.race(lambda c, i: c.post(url).status_code), [302, 302])
        item.refresh_from_db()
        self.assertIn(item.assigned_to_id, (self.one.pk, self.two.pk))
        self.assertEqual(item.status, "in_progress")
        self.assertEqual(ChangeLog.objects.filter(request=item, summary__contains="взял в работу").count(), 1)

    def test_concurrent_layout_save_rejects_stale_version(self):
        version = hall_version(HallTable.objects.all())
        row = {field: getattr(self.table, field) for field in
               ("id", "label", "kind", "shape", "x", "y", "w", "h", "seats", "note", "is_active", "online_service")}
        def update(c, i):
            return c.post(reverse("hall_save"), json.dumps({
                "version": version, "tables": [{**row, "x": 200+i*50}], "deleted": []
            }), content_type="application/json").status_code
        self.assertEqual(sorted(self.race(update)), [200, 409])
        self.table.refresh_from_db()
        self.assertIn(self.table.x, (200, 250))
        self.assertEqual(ChangeLog.objects.filter(summary__startswith="Изменена схема зала").count(), 1)

    def test_same_table_cannot_seat_two_bookings(self):
        bookings = [self.book(), self.book()]
        def seat(c, i):
            item = bookings[i]
            return c.post(reverse("hall_seat"), {"action": "seated", "request": item.pk,
                          "version": item.updated_at.isoformat()}).status_code
        self.assertEqual(self.race(seat), [302, 302])
        self.assertEqual(GuestRequest.objects.filter(table=self.table, shift_state="seated").count(), 1)
        self.assertEqual(HallOccupancy.objects.filter(table=self.table, ended_at__isnull=True).count(), 1)
