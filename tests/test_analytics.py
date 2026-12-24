from datetime import date, datetime, time, timedelta
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from operations.analytics import Period, build_report, parse_period, merge
from operations.booking import business_date
from operations.models import AnalyticsTracking, GuestRequest, HallTable, HallOccupancy, ChangeLog, StaffShift, ShiftTable, VenueException
from operations.occupancy import sync_occupancy, shift_cutoff
from operations.roles import ADMIN, BARTENDER, CHIEF, WAITER
from operations.tests import PLAIN_STATIC
from operations.views import version_of


def moment(day, h, m=0):
    return timezone.make_aware(datetime.combine(day, time(h, m)))


@override_settings(STORAGES=PLAIN_STATIC)
class AnalyticsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for role, name in [(CHIEF, "chief"), (ADMIN, "admin"), (BARTENDER, "bar"), (WAITER, "waiter")]:
            user = get_user_model().objects.create_user(name, is_staff=True)
            user.groups.add(Group.objects.get(name=role))
            setattr(cls, name, user)
        cls.t1 = HallTable.objects.create(label="Analytics 1")
        cls.t2 = HallTable.objects.create(label="Analytics 2")
        HallTable.objects.exclude(pk__in=[cls.t1.pk, cls.t2.pk]).update(is_active=False)
        cls.friday = date(2026, 12, 4)
        cls.now = moment(cls.friday + timedelta(days=1), 3)
        AnalyticsTracking.objects.filter(pk=1).update(started_at=moment(cls.friday, 12))

    def item(self, **fields):
        defaults = dict(service="table", name="PRIVATE_PERSON", phone="+79001112233", visit_date=self.friday,
                        visit_time=time(18), duration_minutes=120, guests=3, status="confirmed", table=self.t1)
        return GuestRequest.objects.create(**(defaults | fields))

    def report(self, service=""):
        return build_report(Period(self.friday, self.friday, service), self.now)

    def test_permissions_and_csv(self):
        item = self.item()
        for user in (self.admin, self.bar, self.waiter):
            user.user_permissions.add(Permission.objects.get(codename="view_analytics"))
            self.client.force_login(user)
            for route in ("analytics", "analytics_export"):
                self.assertEqual(self.client.get(reverse(route)).status_code, 403)
        self.client.force_login(self.chief)
        page = self.client.get(reverse("analytics"))
        self.assertContains(page, "Аналитика")
        self.assertNotContains(page, item.name)
        self.assertIn("no-store", page.headers["Cache-Control"])
        res = self.client.get(reverse("analytics_export"), {"date_from": str(self.friday), "date_to": str(self.friday)})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.content.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(item.name, res.content.decode())
        self.assertNotIn(item.phone, res.content.decode())

    def test_invalid_filters(self):
        self.client.force_login(self.chief)
        for params in ({"date_from":"bad"}, {"date_from":"2026-01-01", "date_to":"2025-01-01"},
                       {"date_from":"2020-01-01", "date_to":"2026-01-01"}, {"service":"bad"}):
            self.assertEqual(self.client.get(reverse("analytics"), params).status_code, 400)
            self.assertEqual(self.client.get(reverse("analytics_export"), params).status_code, 400)

    def test_presets_shift_boundary(self):
        p = parse_period({"preset":"7"}, self.now)
        self.assertEqual(p.end, self.friday)
        self.assertEqual(p.days, 7)
        self.assertEqual(p.bounds[1], shift_cutoff(self.friday))

    def test_bookings_and_completed(self):
        self.item(status="completed")
        self.item(status="cancelled")
        self.item(status="completed", phone="", is_walkin=True, guests=2)
        self.item(status="completed", service="bowling")
        r = self.report("table")
        self.assertEqual(r["counts"]["bookings"], 2)
        self.assertEqual(r["counts"]["completed"], 2)
        self.assertEqual(r["counts"]["walkins"], 1)
        self.assertEqual(r["counts"]["guests"], 5)
        self.assertEqual(r["cancel_rate"], 50)

    def test_repeat_crm_previous_visits(self):
        self.item(status="completed", visit_date=self.friday-timedelta(days=7))
        self.item(status="completed", phone="8 900 111 22 33")
        self.item(status="completed", phone="+79003334455")
        self.item(status="cancelled", phone="+79003334455")
        self.item(status="completed", phone="", is_walkin=True)
        r = self.report()
        self.assertEqual(r["counts"]["unique_customers"], 2)
        self.assertEqual(r["counts"]["repeat_customers"], 1)
        self.assertEqual(r["repeat_rate"], 50)

    def test_plan_overlap_join_night(self):
        a = self.item(visit_time=time(23), duration_minutes=180)
        a.extra_tables.add(self.t2)
        self.item(visit_time=time(0,30), duration_minutes=120)
        self.item(visit_time=time(13), status="cancelled")
        self.item(visit_time=None)
        r = self.report()
        self.assertEqual(r["planned_hours"], 6)
        self.assertEqual(r["capacity_hours"], 28)
        self.assertEqual(r["planned_rate"], 21.4)
        self.assertEqual(r["quality"]["missing_time"], 1)
        self.assertEqual(r["heatmap"][4]["cells"][-1]["value"], 100)

    def test_default_duration_and_unassigned(self):
        self.item(duration_minutes=None)
        self.item(table=None)
        r = self.report()
        self.assertEqual(r["planned_hours"], 2)
        self.assertEqual(r["quality"]["default_duration"], 1)
        self.assertEqual(r["quality"]["unassigned"], 1)

    def test_closed_day_no_capacity(self):
        day = self.friday - timedelta(days=4)
        self.item(visit_date=day)
        r = build_report(Period(day, day), self.now)
        self.assertEqual(r["capacity_hours"], 0)
        self.assertIsNone(r["planned_rate"])
        self.assertEqual(r["quality"]["outside"], 1)
        self.assertIsNone(r["actual_hours"])

    def test_tracking_session_join_transfer_close(self):
        item = self.item(shift_state="seated")
        sync_occupancy(item, moment(self.friday, 18))
        item.shift_state = "bill"
        sync_occupancy(item, moment(self.friday, 18, 30))
        self.assertEqual(HallOccupancy.objects.filter(request=item).count(), 1)
        item.extra_tables.add(self.t2)
        sync_occupancy(item, moment(self.friday, 19))
        item.extra_tables.clear()
        sync_occupancy(item, moment(self.friday, 20))
        item.status = "completed"
        sync_occupancy(item, moment(self.friday, 21))
        r = self.report()
        self.assertEqual(r["actual_hours"], 4)
        self.assertEqual(r["open_count"], 0)

    def test_no_invented_history_and_cutoff(self):
        item = self.item(shift_state="seated")
        sync_occupancy(item, moment(self.friday, 23))
        old = self.item(status="completed", visit_date=self.friday-timedelta(days=1))
        sync_occupancy(old, self.now)
        now = moment(self.friday+timedelta(days=2), 18)
        r = build_report(Period(self.friday-timedelta(days=1), self.friday), now)
        self.assertEqual(r["actual_hours"], 5)
        self.assertTrue(r["actual_partial"])
        self.assertEqual(r["open_count"], 1)
        self.assertIsNone(r["days"][0]["actual"])

    def test_actual_overlap_no_double_count(self):
        for start,end in ((18,20),(19,21)):
            item = self.item()
            HallOccupancy.objects.create(request=item, table=self.t1, table_label=self.t1.label,
                service="table", business_day=self.friday, started_at=moment(self.friday,start), ended_at=moment(self.friday,end))
        self.assertEqual(self.report()["actual_hours"], 3)

    def test_actions_and_incoming_date(self):
        item = self.item(assigned_to=self.admin, consent_at=moment(self.friday, 12), status="completed")
        GuestRequest.objects.filter(pk=item.pk).update(created_at=moment(self.friday, 12))
        log = ChangeLog.objects.create(request=item, actor=self.waiter, action="updated", summary="PRIVATE_LOG")
        ChangeLog.objects.filter(pk=log.pk).update(created_at=moment(self.friday, 12, 30))
        r = self.report()
        self.assertEqual(r["counts"]["incoming"], 1)
        self.assertEqual(r["response_median"], 30)
        records = {row["login"]:row for row in r["staff"]}
        self.assertEqual(records["admin"]["completed"], 1)
        self.assertEqual(records["waiter"]["actions"], 1)

    def test_hall_seat_endpoint_records_actual(self):
        # Реальное время относительно миграции, API официанта.
        item = self.item(visit_date=business_date())
        self.client.force_login(self.waiter)
        shift = StaffShift.objects.create(employee=self.waiter)
        ShiftTable.objects.create(shift=shift, table=self.t1)
        for action in ("seated","bill","free"):
            item.refresh_from_db()
            res = self.client.post(reverse("hall_seat"), {"action":action,"request":item.pk,"table":self.t1.pk,"version":version_of(item)})
            self.assertEqual(res.status_code,302)
        row = HallOccupancy.objects.get(request=item)
        self.assertIsNotNone(row.ended_at)
        self.assertGreaterEqual(row.ended_at,row.started_at)
