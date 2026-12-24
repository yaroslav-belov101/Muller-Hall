"""Regression tests for the v32 stabilization release."""
import json
from datetime import date, datetime, time, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from operations.analytics import Period, build_report
from operations.booking import business_date
from operations.hall_data import hall_version
from operations.models import (ChangeLog, GuestRequest, HallTable, StaffShift, ShiftTable,
                               VenueException, VenueSettings)
from operations.roles import ADMIN, BARTENDER, CHIEF, WAITER
from operations.staff_views import version
from operations.tests import PLAIN_STATIC
from operations.views import version_of

User = get_user_model()


@override_settings(STORAGES=PLAIN_STATIC)
class ShiftRegressionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for name, role in (("chief", CHIEF), ("manager", ADMIN), ("waiter", WAITER),
                           ("second", WAITER), ("bar", BARTENDER)):
            employee = User.objects.create_user(username=name, is_staff=True)
            employee.groups.add(Group.objects.get(name=role))
            setattr(cls, name, employee)
        cls.table = HallTable.objects.filter(is_active=True, kind="table").first()
        cls.other = HallTable.objects.filter(is_active=True, kind="table").exclude(pk=cls.table.pk).first()
        cls.shift = StaffShift.objects.create(employee=cls.waiter)
        cls.target = StaffShift.objects.create(employee=cls.second)
        cls.assignment = ShiftTable.objects.create(shift=cls.shift, table=cls.table)

    def workspace(self, action, **data):
        return self.client.post(reverse("workspace"), {"action": action, **data})

    def test_release_stale_assignment_after_out_of_band_role_change(self):
        self.waiter.groups.set([Group.objects.get(name=BARTENDER)])
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(reverse("workspace")), "Снять")
        self.assertEqual(self.workspace("release", shift=self.shift.pk, table=self.table.pk).status_code, 302)
        self.assertFalse(ShiftTable.objects.filter(pk=self.assignment.pk, active=True).exists())

    def test_role_change_closes_shift(self):
        self.client.force_login(self.chief)
        response = self.client.post(reverse("employee_edit", args=[self.waiter.pk]), {
            "username": self.waiter.username, "first_name": "", "last_name": "",
            "role": BARTENDER, "active": "on", "version": version(self.waiter),
        })
        self.assertEqual(response.status_code, 302)
        self.shift.refresh_from_db()
        self.assertIsNotNone(self.shift.ended_at)
        self.assertFalse(ShiftTable.objects.filter(pk=self.assignment.pk, active=True).exists())
        self.assertTrue(ChangeLog.objects.filter(summary__contains="смена закрыта").exists())

    def test_deactivation_closes_shift_but_regular_name_edit_preserves_it(self):
        self.client.force_login(self.chief)
        url = reverse("employee_edit", args=[self.waiter.pk])
        data = {"username": self.waiter.username, "first_name": "Иван", "last_name": "",
                "role": WAITER, "active": "on", "version": version(self.waiter)}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.shift.refresh_from_db()
        self.assertIsNone(self.shift.ended_at)
        self.waiter.refresh_from_db()
        data.pop("active")
        data["version"] = version(self.waiter)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.shift.refresh_from_db()
        self.assertIsNotNone(self.shift.ended_at)
        self.assertFalse(ShiftTable.objects.filter(pk=self.assignment.pk, active=True).exists())

    def test_manager_force_close_with_role_boundaries(self):
        chief_shift = StaffShift.objects.create(employee=self.chief)
        self.client.force_login(self.waiter)
        self.assertEqual(self.workspace("force_close", shift=self.target.pk).status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.workspace("force_close", shift=chief_shift.pk).status_code, 403)
        self.assertEqual(self.workspace("force_close", shift=self.shift.pk).status_code, 302)
        self.shift.refresh_from_db()
        self.assertIsNotNone(self.shift.ended_at)
        self.assertFalse(ShiftTable.objects.filter(pk=self.assignment.pk, active=True).exists())
        self.assertContains(self.client.get(reverse("workspace")), "Последние завершённые смены")

    def test_transfer_keeps_history_and_rejects_stale_request(self):
        self.client.force_login(self.manager)
        data = {"shift": self.target.pk, "table": self.table.pk, "assignment": self.assignment.pk}
        self.assertEqual(self.workspace("transfer", **data).status_code, 302)
        self.assignment.refresh_from_db()
        self.assertFalse(self.assignment.active)
        row = ShiftTable.objects.get(table=self.table, active=True)
        self.assertEqual(row.shift_id, self.target.pk)
        # Reusing a prior assignment ID must not take the table from its current owner.
        self.assertEqual(self.workspace("transfer", **{**data, "shift": self.shift.pk}).status_code, 302)
        self.assertEqual(ShiftTable.objects.get(table=self.table, active=True).pk, row.pk)
        self.assertEqual(ShiftTable.objects.filter(table=self.table).count(), 2)

    def test_snapshot_and_actions_only_for_assigned_resources_including_joined_tables(self):
        item = GuestRequest.objects.create(service="table", name="PRIVATE_PERSON", phone="+79000000000",
            status="confirmed", table=self.table, visit_date=business_date(), visit_time=time(18))
        item.extra_tables.add(self.other)
        self.client.force_login(self.waiter)
        data = self.client.get(reverse("hall_snapshot")).json()
        self.assertEqual(data["myTableIds"], [self.table.pk])
        self.assertNotIn("PRIVATE_PERSON", json.dumps(data, ensure_ascii=False))
        self.assertContains(self.client.get(reverse("workspace")), f"?table={self.table.pk}")
        payload = {"action": "seated", "request": item.pk, "version": version_of(item)}
        self.assertEqual(self.client.post(reverse("hall_seat"), payload).status_code, 403)
        ShiftTable.objects.create(shift=self.shift, table=self.other)
        self.assertEqual(self.client.post(reverse("hall_seat"), payload).status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.shift_state, "seated")
        self.workspace("close")
        self.assertEqual(self.client.get(reverse("hall_snapshot")).json()["myTableIds"], [])

    def test_hidden_table_released_and_historical_resource_protected(self):
        self.client.force_login(self.chief)
        snap = self.client.get(reverse("hall_snapshot")).json()
        table = next(t for t in snap["tables"] if t["id"] == self.table.pk)
        table["is_active"] = False
        url = reverse("hall_save")
        data = {"version": snap["layoutVersion"], "tables": [table], "deleted": []}
        self.assertEqual(self.client.post(url, json.dumps(data), content_type="application/json").status_code, 200)
        self.assignment.refresh_from_db()
        self.assertFalse(self.assignment.active)
        version_value = hall_version(HallTable.objects.all())
        result = self.client.post(url, json.dumps({
            "version": version_value, "tables": [], "deleted": [self.table.pk],
        }), content_type="application/json")
        self.assertEqual(result.status_code, 400)
        self.assertTrue(HallTable.objects.filter(pk=self.table.pk).exists())


@override_settings(STORAGES=PLAIN_STATIC, PUBLIC_REQUEST_LIMIT=1000, REQUEST_NOTIFICATION_EMAIL="")
class BookingPolicyRegressionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.now = timezone.make_aware(datetime(2030, 1, 4, 12))
        self.clock = patch("django.utils.timezone.now", return_value=self.now)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.config = VenueSettings.objects.create(pk=1, weekly=["12:00-20:00"]*7, horizon=2)
        self.day = business_date(self.now) + timedelta(days=1)

    def submit(self, **overrides):
        data = {"service": "table", "name": "Test", "phone": "+79000000000",
                "date": self.day.isoformat(), "time": "18:00", "duration": 120,
                "mode": "review", "people": 2, "consent": True}
        data.update(overrides)
        return self.client.post(reverse("create_public_request"), json.dumps(data), content_type="application/json")

    def test_horizon_applies_to_review_and_banquet(self):
        day = (self.day + timedelta(days=2)).isoformat()
        self.assertEqual(self.submit(date=day).status_code, 400)
        self.assertEqual(self.submit(date=day, service="banquet", guests=20, time=None).status_code, 400)
        self.assertFalse(GuestRequest.objects.exists())

    def test_review_duration_must_fit_opening_hours(self):
        self.assertEqual(self.submit(time="19:00").status_code, 400)
        self.assertEqual(self.submit(time="18:00").status_code, 201)
        self.assertEqual(self.submit(service="banquet", guests=30, time=None).status_code, 201)
        self.assertEqual(GuestRequest.objects.count(), 2)

    def test_overnight_exception_uses_real_end_time(self):
        VenueException.objects.create(day=self.day, hours="18:00-02:00")
        self.assertEqual(self.submit(time="01:00", duration=60).status_code, 201)
        self.assertEqual(self.submit(time="01:00", duration=90).status_code, 400)


class ClosedResourceAnalyticsTests(TestCase):
    def test_exceptions_reduce_capacity_and_heatmap_follows_custom_hours(self):
        HallTable.objects.all().update(is_active=False)
        a = HallTable.objects.create(label="v32 A")
        b = HallTable.objects.create(label="v32 B")
        day = date(2030, 1, 4)
        exception = VenueException.objects.create(day=day, hours="09:00-11:00")
        exception.closed_tables.add(b)
        for t in (a, b):
            GuestRequest.objects.create(service="table", name="Guest", phone="", visit_date=day,
                table=t, visit_time=time(9), duration_minutes=120, status="confirmed")
        now = timezone.make_aware(datetime(2030, 1, 4, 18))
        result = build_report(Period(day, day), now)
        self.assertEqual(result["planned_hours"], 2)
        self.assertEqual(result["capacity_hours"], 2)
        self.assertEqual(result["planned_rate"], 100)
        self.assertEqual(result["quality"]["closed_resource"], 1)
        self.assertEqual(result["heat_hours"], ["09", "10"])
        self.assertEqual([c["value"] for c in result["heatmap"][4]["cells"]], [100, 100])
        rows = {r["name"]: r for r in result["tables"]}
        self.assertIsNone(rows[b.label]["rate"])
