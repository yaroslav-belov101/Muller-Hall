import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, time
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from operations.booking import business_date, table_conflicts
from operations.models import BookingNotice, ChangeLog, GuestRequest, HallTable, PublicSubmission
from operations.tests import PLAIN_STATIC, valid_payload, make_user
from operations.views import version_of, csv_safe


def configure():
    HallTable.objects.update(online_service="")
    table, _ = HallTable.objects.get_or_create(label="40")
    table.online_service, table.seats = "table", 4
    table.save()
    day = business_date() + timedelta(days=2)
    if day.weekday() == 0:
        day += timedelta(days=1)
    return table, day


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", PUBLIC_REQUEST_LIMIT=100)
class SubmissionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.table, self.day = configure()
        self.payload = valid_payload(service="table", date=self.day.isoformat(), mode="scheduled",
                                     submission_key=str(uuid4()), people=2, duration=120)

    def post(self, **overrides):
        return self.client.post(reverse("create_public_request"), json.dumps({**self.payload, **overrides}),
                                content_type="application/json")

    @patch("operations.public_views.notify_staff_of_request")
    def test_receipt_reuses_request_and_notice_after_slot_is_taken(self, notify):
        first = self.post()
        self.assertEqual(first.status_code, 201)
        second = self.post()
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.json()["replayed"])
        self.assertEqual(second.json()["availability"], "available")
        self.assertEqual(GuestRequest.objects.count(), 1)
        self.assertEqual(BookingNotice.objects.count(), 1)
        self.assertEqual(ChangeLog.objects.count(), 1)
        self.assertEqual(PublicSubmission.objects.count(), 1)
        notify.assert_called_once()
        self.assertNotContains(self.client.get(second.json()["status_url"]), self.payload["phone"])

    def test_changed_payload_requires_new_key(self):
        self.assertEqual(self.post().status_code, 201)
        result = self.post(name="Другой гость")
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.json()["code"], "idempotency_conflict")
        self.assertNotIn("status_url", result.json())
        self.assertEqual(GuestRequest.objects.count(), 1)

    def test_review_does_not_hold_resource(self):
        self.assertEqual(self.post(mode="review").status_code, 201)
        self.assertIsNone(GuestRequest.objects.get().table_id)
        self.assertEqual(self.post(mode="review").status_code, 200)
        self.assertEqual(self.post(mode="scheduled").status_code, 409)

    def test_malformed_nested_and_numeric_inputs(self):
        for bad in ({"service": []}, {"service": {}}, {"mode": []}, {"slot_checked": "true"},
                    {"slot_checked": False}, {"submission_key": "junk"}, {"submission_key": None},
                    {"people": "9"*5000}, {"duration": "9"*5000}, {"name": "\ud800"},
                    {"date": "9999-12-30"}):
            with self.subTest(bad=str(bad)[:70]):
                self.assertEqual(self.post(**bad).status_code, 400)
        self.assertFalse(GuestRequest.objects.exists())

    def test_receipt_retries_after_visit_time_and_deletes_with_request(self):
        first = self.post()
        self.assertEqual(first.status_code, 201)
        with patch("django.utils.timezone.now", return_value=timezone.now() + timedelta(days=5)):
            self.assertEqual(self.post().status_code, 200)
        GuestRequest.objects.all().delete()
        self.assertFalse(PublicSubmission.objects.exists())

    def test_bad_purge_duration_is_rejected(self):
        self.post()
        with self.assertRaises(CommandError):
            call_command("purge_requests", "--days", "-1")
        self.assertEqual(PublicSubmission.objects.count(), 1)


@override_settings(STORAGES=PLAIN_STATIC)
class ManualConflictTests(TestCase):
    def setUp(self):
        self.table, self.day = configure()
        self.client.force_login(make_user("v25admin", "Администратор"))
        self.first = self.create(table=self.table)
        self.second = self.create()

    def create(self, **kwargs):
        data = dict(service="table", name="Гость", phone="+79000000000",
                    visit_date=self.day, visit_time=time(19), guests=2, status="confirmed")
        return GuestRequest.objects.create(**(data | kwargs))

    def test_assignment_requires_explicit_acknowledgement_and_logs_it(self):
        url = reverse("set_request_table", args=[self.second.pk])
        data = {"table": self.table.pk, "version": version_of(self.second)}
        response = self.client.post(url, data, follow=True)
        self.assertContains(response, "Подтвердите пересечение")
        self.second.refresh_from_db()
        self.assertIsNone(self.second.table_id)
        self.client.post(url, data | {"confirm_conflict": "1"})
        self.second.refresh_from_db()
        self.assertEqual(self.second.table_id, self.table.pk)
        self.assertTrue(ChangeLog.objects.filter(request=self.second, summary__contains="подтвердил размещение").exists())

    def test_card_edit_conflict_blocked(self):
        url = reverse("request_detail", args=[self.second.pk])
        data = {"version": version_of(self.second), "service": "table", "name": self.second.name, "phone": self.second.phone,
                "visit_date": self.day.isoformat(), "visit_time": "19:00", "guests": 2, "table": self.table.pk}
        self.assertContains(self.client.post(url, data), "Подтвердите пересечение")
        self.second.refresh_from_db()
        self.assertIsNone(self.second.table_id)
        self.assertEqual(self.client.post(url, data | {"confirm_conflict": "1"}).status_code, 302)
        self.second.refresh_from_db()
        self.assertEqual(self.second.table_id, self.table.pk)

    def test_unknown_time_in_adjacent_shift_detected_for_extra_only(self):
        a = self.create(visit_time=time(3, 30), table=self.table)
        b = self.create(visit_date=self.day + timedelta(days=1), visit_time=None)
        b.extra_tables.add(self.table)
        self.assertIn(b.pk, [c.request.pk for c in table_conflicts(a)])
        self.assertIn(a.pk, [c.request.pk for c in table_conflicts(b)])

    def test_reopening_conflicted_request_requires_confirmation(self):
        self.second.table = self.table
        self.second.status = "cancelled"
        self.second.save()
        url = reverse("update_request_status", args=[self.second.pk])
        payload = {"status": "confirmed", "version": version_of(self.second)}
        self.client.post(url, payload)
        self.second.refresh_from_db()
        self.assertEqual(self.second.status, "cancelled")
        self.client.post(url, payload | {"confirm_conflict": "1"})
        self.second.refresh_from_db()
        self.assertEqual(self.second.status, "confirmed")

    def test_future_booking_cannot_be_seated(self):
        self.client.post(reverse("hall_seat"), {"action": "seated", "request": self.first.pk,
                                                "version": version_of(self.first)})
        self.first.refresh_from_db()
        self.assertEqual(self.first.shift_state, "")

    def test_live_booking_cannot_be_moved_to_other_day(self):
        self.first.shift_state = "seated"
        self.first.visit_date = business_date()
        self.first.save()
        data = {"version": version_of(self.first), "service": "table", "name": self.first.name,
                "phone": self.first.phone, "visit_date": self.day.isoformat(), "visit_time": "19:00",
                "guests": 2, "table": self.table.pk, "confirm_conflict": "1"}
        self.assertContains(self.client.post(reverse("request_detail", args=[self.first.pk]), data),
                            "Нельзя переносить дату")
        self.first.refresh_from_db()
        self.assertEqual(self.first.visit_date, business_date())

    def test_invalid_filter_never_broadens_export(self):
        self.client.force_login(make_user("v25chief", "Главный администратор"))
        for name in ("request_list", "export_requests"):
            for params in ({"date_from": "2026-02-31"}, {"date_to": "anything"},
                           {"date_from": "2026-12-20", "date_to": "2026-12-19"}):
                self.assertEqual(self.client.get(reverse(name), params).status_code, 400)

    def test_csv_escapes_numeric_expressions_and_leading_spaces(self):
        for value in ("+1-2", "-5+3", "  =1+1", "\tordinary", "\ntext", "+79000000000"):
            self.assertEqual(csv_safe(value), "'" + value)
        self.assertEqual(csv_safe("Обычный текст"), "Обычный текст")

    def test_huge_or_unicode_ids_do_not_raise(self):
        for bad in ("9"*5000, "²", "9223372036854775808"):
            self.assertEqual(self.client.post(reverse("set_request_table", args=[self.second.pk]), {"table": bad}).status_code, 302)
            self.assertEqual(self.client.post(reverse("hall_seat"), {"action": "seated", "request": bad}).status_code, 404)


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", PUBLIC_REQUEST_LIMIT=100)
class ConcurrentBookingTests(TransactionTestCase):
    def setUp(self):
        if connection.vendor == "sqlite" and connection.creation.is_in_memory_db(connection.settings_dict["NAME"]):
            self.skipTest("Use MULLER_TEST_DB for the real SQLite WAL concurrency test.")
        cache.clear()
        self.table, day = configure()
        self.payload = valid_payload(service="table", date=day.isoformat(), mode="scheduled", people=2, duration=120,
                                     submission_key=str(uuid4()))

    def concurrently(self, a, b):
        barrier = Barrier(2)
        def submit(data):
            try:
                barrier.wait(timeout=10)
                return Client().post(reverse("create_public_request"), json.dumps(data),
                                     content_type="application/json").status_code
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            one, two = pool.submit(submit, a), pool.submit(submit, b)
            return sorted([one.result(timeout=30), two.result(timeout=30)])

    def test_same_key_concurrent_requests_create_single_receipt(self):
        self.assertEqual(self.concurrently(self.payload, self.payload), [200, 201])
        self.assertEqual((GuestRequest.objects.count(), PublicSubmission.objects.count(), BookingNotice.objects.count()), (1, 1, 1))

    def test_two_different_guests_last_slot_only_one_booking(self):
        other = self.payload | {"submission_key": str(uuid4()), "name": "Другой гость"}
        self.assertEqual(self.concurrently(self.payload, other), [201, 409])
        self.assertEqual(GuestRequest.objects.filter(table=self.table).count(), 1)
