import json
from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from operations.models import GuestRequest, HallTable
from operations.public_booking import Availability, Search, parse_search, starts
from operations.tests import PLAIN_STATIC, valid_payload


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="")
class PublicAvailabilityTests(TestCase):
    def setUp(self):
        cache.clear()
        HallTable.objects.update(online_service="")
        self.table = HallTable.objects.get(label="40")
        self.table.online_service = "table"
        self.table.seats = 4
        self.table.save()
        self.day = timezone.localdate() + timedelta(days=2)
        while self.day.weekday() == 0:
            self.day += timedelta(days=1)
        self.params = dict(service="table", date=self.day.isoformat(), people=2, duration=120)

    def get_slots(self, **overrides):
        return self.client.get(reverse("public_availability"), {**self.params, **overrides})

    def post(self, **kwargs):
        data = valid_payload(**self.params, slot_checked=True)
        data.update(kwargs)
        return self.client.post(reverse("create_public_request"), json.dumps(data), content_type="application/json")

    def book(self, **kwargs):
        data = dict(service="table", name="Секретное имя", phone="+79001111111",
                    visit_date=self.day, visit_time=time(19), duration_minutes=120,
                    guests=2, table=self.table, status="confirmed")
        data.update(kwargs)
        return GuestRequest.objects.create(**data)

    def test_intervals_privacy_and_cache(self):
        self.book()
        response = self.get_slots()
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        slots = {slot["time"]: slot["status"] for slot in response.json()["slots"]}
        self.assertEqual(slots["17:00"], "available")
        self.assertEqual(slots["17:30"], "unavailable")
        self.assertEqual(slots["19:00"], "unavailable")
        self.assertEqual(slots["21:00"], "available")
        self.assertTrue(all(set(slot) == {"time", "next_day", "status"} for slot in response.json()["slots"]))
        self.assertNotContains(response, "Секретное имя")
        self.assertNotContains(response, "79001111111")

    def test_extra_table_conflict(self):
        booking = self.book(table=None, service="banquet")
        booking.extra_tables.add(self.table)
        self.assertEqual(dict((s["time"], s["status"]) for s in self.get_slots().json()["slots"])["19:00"], "unavailable")

    def test_unallocated_request_is_review(self):
        self.book(table=None)
        self.assertEqual(dict((s["time"], s["status"]) for s in self.get_slots().json()["slots"])["19:00"], "review")

    def test_missing_capacity_and_unconfigured_service(self):
        self.table.seats = None
        self.table.save()
        self.assertTrue(all(s["status"] == "review" for s in self.get_slots().json()["slots"]))
        self.assertTrue(all(s["status"] == "review" for s in self.get_slots(service="bowling").json()["slots"]))

    def test_public_request_holds_resource_but_is_not_confirmed(self):
        first = self.post()
        self.assertEqual(first.status_code, 201, first.content)
        item = GuestRequest.objects.get()
        self.assertEqual(item.table, self.table)
        self.assertEqual(item.status, GuestRequest.Status.NEW)
        self.assertEqual(first.json()["availability"], "available")
        second = self.post()
        self.assertEqual(second.status_code, 409, second.content)
        self.assertEqual(GuestRequest.objects.count(), 1)
        item.status = "cancelled"
        item.save()
        self.assertEqual(self.post().status_code, 201)

    def test_review_request_without_table(self):
        response = self.post(service="bowling")
        self.assertEqual(response.status_code, 201)
        item = GuestRequest.objects.get()
        self.assertIsNone(item.table_id)
        self.assertEqual(response.json()["availability"], "review")

    def test_strict_request_rejects_bad_time_and_duration(self):
        self.assertEqual(self.post(time="19:15").status_code, 400)
        self.assertEqual(self.post(time="22:30", duration=240).status_code, 400)
        self.assertEqual(self.post(duration="").status_code, 400)
        self.assertFalse(GuestRequest.objects.exists())

    def test_invalid_queries(self):
        for kwargs in ({"service": "banquet"}, {"people": 0}, {"people": 31},
                       {"duration": 33}, {"date": "nope"}, {"date": "2050-01-01"}):
            self.assertEqual(self.get_slots(**kwargs).status_code, 400)

    def test_schedule_monday_friday_and_past(self):
        zone = timezone.get_current_timezone()
        now = timezone.make_aware(datetime(2026, 12, 18, 19, 10), zone)
        search = parse_search("table", "2026-12-18", 2, 60, now)
        values = starts(search, now)
        self.assertEqual(values[0].strftime("%H:%M"), "19:30")
        self.assertEqual(values[-1].strftime("%d %H:%M"), "19 01:00")
        self.assertEqual(starts(Search("table", search.day + timedelta(days=3), 2, 60), now), [])

    def test_overdue_seated_is_not_available(self):
        now = timezone.make_aware(datetime(2026, 12, 18, 19, 30))
        self.book(visit_date=now.date(), visit_time=time(16), shift_state="seated")
        search = parse_search("table", now.date(), 2, 120, now)
        self.assertNotEqual(Availability(search, now).check_time(time(20))[0], "available")

    def test_signed_status_page_updates_without_private_data(self):
        response = self.post(name="Секретное имя", phone="+79001111111", comment="секретный комментарий")
        url = response.json()["status_url"]
        page = self.client.get(url)
        self.assertContains(page, "Новая")
        self.assertNotContains(page, "Секретное имя")
        self.assertNotContains(page, "79001111111")
        self.assertNotContains(page, "секретный комментарий")
        self.assertEqual(page.headers["Referrer-Policy"], "strict-origin")
        self.assertIn("no-store", page.headers["Cache-Control"])
        self.assertIn("noindex", page.headers["X-Robots-Tag"])
        GuestRequest.objects.update(status="confirmed")
        self.assertContains(self.client.get(url), "Подтверждена")
        self.assertEqual(self.client.get(url[:-1] + "x/").status_code, 404)
        with patch("django.core.signing.time.time", return_value=timezone.now().timestamp() + 121 * 86400):
            self.assertEqual(self.client.get(url).status_code, 404)
