"""Actual service time contract, joined resources and privacy."""
from datetime import datetime, time, timedelta
from django.test import TestCase, RequestFactory
from django.utils import timezone
from operations.hall_data import hall_snapshot_data
from operations.booking import business_date
from operations.models import GuestRequest, HallOccupancy, HallTable
from operations.tests import make_user


class HallExperienceTests(TestCase):
    def setUp(self):
        self.now = timezone.make_aware(datetime(2030, 1, 4, 12))
        self.day = business_date(self.now)
        self.table = HallTable.objects.get(label="40")
        self.extra = HallTable.objects.get(label="41")
        self.waiter = make_user("waiter-v39", "Официант")
        self.admin = make_user("admin-v39", "Администратор")
        self.item = GuestRequest.objects.create(name="PRIVATE", phone="+79000000000",
            service="table", visit_date=self.day, visit_time=time(10), status="confirmed",
            table=self.table, guests=2, shift_state="seated")
        self.item.extra_tables.add(self.extra)

    def occupancy(self, table, **overrides):
        return HallOccupancy.objects.create(**{
            "request": self.item, "table": table, "table_label": table.label, "service": "table",
            "business_day": self.day, "started_at": self.now-timedelta(minutes=40), **overrides})

    def snapshot(self, user=None, day=None):
        request = RequestFactory().get("/staff/hall/")
        request.user = user or self.waiter
        return hall_snapshot_data(request, day or self.day, self.now)

    def test_joined_tables_have_distinct_actual_start(self):
        first = self.occupancy(self.table)
        second = self.occupancy(self.extra, started_at=self.now-timedelta(minutes=5))
        data = self.snapshot()
        for table, entry in [(self.table, first), (self.extra, second)]:
            booking = data["bookings"][table.pk][0]
            self.assertEqual(datetime.fromisoformat(booking["serviceStartedAt"]), entry.started_at)
            self.assertNotEqual(booking["name"], "PRIVATE")
            self.assertEqual(booking["phone"], "")
        self.assertEqual(datetime.fromisoformat(data["serverNow"]), self.now)
        self.assertEqual(self.snapshot(self.admin)["bookings"][self.table.pk][0]["name"], "PRIVATE")

    def test_no_invented_start_for_legacy_or_future_occupancy(self):
        self.occupancy(self.table, ended_at=self.now-timedelta(minutes=20))
        self.occupancy(self.extra, started_at=self.now+timedelta(minutes=1))
        data = self.snapshot()
        for table in (self.table, self.extra):
            self.assertIsNone(data["bookings"][table.pk][0]["serviceStartedAt"])

    def test_no_live_timer_for_closed_or_waiting_request(self):
        self.occupancy(self.table)
        self.item.shift_state = ""
        self.item.save(update_fields=["shift_state"])
        self.assertIsNone(self.snapshot()["bookings"][self.table.pk][0]["serviceStartedAt"])
        self.item.shift_state = "seated"
        self.item.status = "completed"
        self.item.save(update_fields=["shift_state","status"])
        self.assertIsNone(self.snapshot()["bookings"][self.table.pk][0]["serviceStartedAt"])

    def test_historical_day_does_not_expose_live_timer(self):
        previous = self.day-timedelta(days=1)
        self.item.visit_date = previous
        self.item.save(update_fields=["visit_date"])
        self.occupancy(self.table, business_day=previous)
        self.assertIsNone(self.snapshot(day=previous)["bookings"][self.table.pk][0]["serviceStartedAt"])
