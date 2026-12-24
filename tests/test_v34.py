"""Public guest experience: no reserved resources until a real booking is created."""
import json
from datetime import datetime, time, timedelta
from uuid import uuid4
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from operations.guest_jobs import process_guest_jobs
from operations.models import (BookingNotice, GuestRequest, HallTable, VenueSettings,
                               VisitReminder, WaitlistEntry)
from operations.roles import ADMIN, CHIEF, WAITER, BARTENDER
from operations.tests import PLAIN_STATIC
from operations.views import status_url, version_of

MAIL_SETTINGS = dict(GUEST_MAIL_ENABLED=True, PUBLIC_BASE_URL="https://muller.example",
                     EMAIL_HOST="smtp.example", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
User = get_user_model()


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", GUEST_MAIL_ENABLED=False)
class GuestExperienceTests(TestCase):
    def setUp(self):
        cache.clear()
        HallTable.objects.update(online_service="")
        self.table = HallTable.objects.filter(is_active=True, kind="table").first()
        self.table.online_service = "table"
        self.table.seats = 4
        self.table.save()
        self.day = timezone.localdate() + timedelta(days=2)
        while self.day.weekday() == 0:
            self.day += timedelta(days=1)
        self.blocker = self.booking("BLOCKER", "confirmed")
        self.default = dict(service="table", date=self.day.isoformat(), time="19:00", people=2,
                            duration=120, name="PRIVATE_WAITLIST", phone="+79001112233",
                            comment="PRIVATE_COMMENT", consent=True, submission_key=str(uuid4()))

    def booking(self, name, status="confirmed", **kwargs):
        return GuestRequest.objects.create(**{
            "name": name, "phone": "+79001110000", "service": "table", "guests": 2,
            "visit_date": self.day, "visit_time": time(19), "duration_minutes": 120,
            "table": self.table, "status": status, "consent_at": timezone.now(), **kwargs})

    def post_wait(self, **kwargs):
        return self.client.post(reverse("waitlist_create"), json.dumps({**self.default, **kwargs}),
                                content_type="application/json")

    def join(self, **kwargs):
        response = self.post_wait(**kwargs)
        self.assertEqual(response.status_code, 201, response.content)
        return WaitlistEntry.objects.latest("created_at"), response.json()["status_url"]

    def free(self):
        self.blocker.status = "cancelled"
        self.blocker.save(update_fields=["status", "updated_at"])

    def test_waitlist_is_separate_and_retries_are_idempotent(self):
        row, url = self.join()
        self.assertEqual(GuestRequest.objects.count(), 1)
        self.assertEqual(self.post_wait().status_code, 200)
        self.assertEqual(self.post_wait(name="different").status_code, 409)
        self.assertEqual(WaitlistEntry.objects.count(), 1)
        response = self.client.get(url)
        self.assertContains(response, "Ожидаем свободное место")
        self.assertNotContains(response, "PRIVATE_WAITLIST")
        self.assertNotContains(response, "PRIVATE_COMMENT")
        self.assertNotContains(response, "79001112233")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(response.headers["Referrer-Policy"], "strict-origin")
        self.assertEqual(self.client.get(url[:-1] + "x/").status_code, 404)
        self.assertEqual(row.status, "waiting")

    def test_claim_only_when_free_and_repeat_redirects_same_booking(self):
        row, url = self.join()
        self.assertEqual(self.client.post(url+"claim/").status_code, 409)
        self.assertEqual(GuestRequest.objects.count(), 1)
        self.free()
        self.assertContains(self.client.get(url), "Время доступно")
        response = self.client.post(url+"claim/")
        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.status, "converted")
        self.assertEqual(row.name, "")
        self.assertEqual(row.phone, "")
        self.assertEqual(row.comment, "")
        self.assertEqual(row.booking.status, "new")
        self.assertEqual(row.booking.table_id, self.table.pk)
        self.assertEqual(row.booking.name, "PRIVATE_WAITLIST")
        self.assertTrue(BookingNotice.objects.filter(request=row.booking, kind="new").exists())
        self.assertEqual(self.client.post(url+"claim/").status_code, 302)
        self.assertEqual(GuestRequest.objects.count(), 2)

    def test_waitlist_never_blocks_booking_and_claim_rescans(self):
        row, url = self.join()
        self.free()
        result = process_guest_jobs()
        self.assertEqual(result["available"], 1)
        self.booking("another guest")
        claim = self.client.post(url+"claim/")
        self.assertEqual(claim.status_code, 409)
        row.refresh_from_db()
        self.assertEqual(row.status, "waiting")
        process_guest_jobs()
        row.refresh_from_db()
        self.assertIsNone(row.available_at)

    def test_disabled_online_and_free_review_cannot_join(self):
        self.assertEqual(self.post_wait(time="17:00").status_code, 409)
        self.assertEqual(self.post_wait(service="bowling").status_code, 409)
        self.assertEqual(self.post_wait(time="19:15").status_code, 400)
        VenueSettings.objects.update_or_create(pk=1, defaults={"online_enabled": False})
        self.assertEqual(self.post_wait().status_code, 400)
        self.assertEqual(WaitlistEntry.objects.count(), 0)

    def test_waitlist_cancel_csrf_and_contacts_removed(self):
        row, url = self.join()
        self.assertEqual(self.client.get(url+"cancel/").status_code, 405)
        self.assertEqual(Client(enforce_csrf_checks=True).post(url+"cancel/").status_code, 403)
        self.assertEqual(self.client.post(url+"cancel/").status_code, 302)
        self.assertEqual(self.client.post(url+"cancel/").status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.status, "cancelled")
        self.assertEqual(row.phone, "")
        self.free()
        self.assertEqual(self.client.post(url+"claim/").status_code, 409)

    def test_expired_scan_clears_contact_and_purge(self):
        row, url = self.join()
        future = timezone.make_aware(datetime.combine(self.day, time(20)))
        self.assertEqual(process_guest_jobs(now=future)["expired"], 1)
        row.refresh_from_db()
        self.assertEqual(row.status, "expired")
        self.assertEqual(row.name, "")
        WaitlistEntry.objects.filter(pk=row.pk).update(created_at=timezone.now()-timedelta(days=400))
        call_command("purge_requests", days=365, dry_run=True)
        self.assertTrue(WaitlistEntry.objects.exists())
        call_command("purge_requests", days=365)
        self.assertFalse(WaitlistEntry.objects.exists())

    def test_staff_queue_role_access(self):
        row, url = self.join()
        for role in (CHIEF, ADMIN, WAITER, BARTENDER):
            user = User.objects.create_user(username=role, is_staff=True)
            user.groups.add(Group.objects.get(name=role))
            self.client.force_login(user)
            result = self.client.get(reverse("staff_waitlist"))
            if role in (ADMIN, CHIEF):
                self.assertContains(result, "PRIVATE_WAITLIST")
                self.assertNotContains(result, url)
            else:
                self.assertEqual(result.status_code, 403)

    def test_suggestions_relevant_and_anonymous(self):
        response = self.client.get(reverse("public_availability"), dict(service="table", date=self.day.isoformat(),
            people=2, duration=120, preferred="19:00"))
        self.assertEqual(response.status_code, 200)
        alternatives = response.json()["alternatives"]
        self.assertTrue(alternatives)
        self.assertLessEqual(len(alternatives), 6)
        self.assertTrue(all(x["status"] == "available" for x in alternatives))
        self.assertEqual(alternatives[0]["date"], self.day.isoformat())
        self.assertIn(alternatives[0]["time"], ["17:00", "21:00"])
        self.assertNotContains(response, "BLOCKER")
        self.assertNotContains(response, "79001110000")

    def test_move_options_exclude_own_booking_and_preserve_when_conflict(self):
        self.free()
        item = self.booking("MOVE")
        self.booking("OTHER", visit_time=time(21))
        url = status_url(item)
        options = self.client.get(url+"move/options/", {"date": self.day.isoformat()})
        self.assertEqual(options.status_code, 200, options.content)
        slots = {x["time"]: x["status"] for x in options.json()["slots"]}
        self.assertEqual(slots["19:00"], "available")
        self.assertEqual(slots["21:00"], "unavailable")
        initial = version_of(item)
        res = self.client.post(url+"move/", {"date": self.day.isoformat(), "time":"21:00", "version": initial})
        self.assertEqual(res.status_code, 409)
        item.refresh_from_db()
        self.assertEqual(item.visit_time, time(19))
        unchanged = self.client.post(url+"move/", {"date": self.day.isoformat(), "time":"19:00", "version":initial})
        self.assertEqual(unchanged.status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.status, "confirmed")
        res = self.client.post(url+"move/", {"date": self.day.isoformat(), "time":"17:00", "version":initial})
        self.assertEqual(res.status_code, 302)
        item.refresh_from_db()
        self.assertEqual((item.visit_time, item.status), (time(17), "new"))

    def test_mail_disabled_and_invalid_email(self):
        self.assertEqual(self.post_wait(reminder_email="guest@example.com").status_code, 400)
        with override_settings(**MAIL_SETTINGS):
            self.assertEqual(self.post_wait(reminder_email="not-an-email").status_code, 400)
            self.assertContains(self.client.get(reverse("home")), "reminder_email")

    @override_settings(**MAIL_SETTINGS)
    def test_waitlist_mail_sent_once_when_available_and_contact_moved(self):
        row, url = self.join(reminder_email="guest@example.com")
        self.assertEqual(process_guest_jobs()["waitlist_sent"], 0)
        self.free()
        self.assertEqual(process_guest_jobs()["waitlist_sent"], 1)
        self.assertEqual(process_guest_jobs()["waitlist_sent"], 0)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("https://muller.example/", mail.outbox[0].body)
        self.assertNotIn("/booking/waitlist/", mail.outbox[0].body)
        self.assertNotIn("PRIVATE_WAITLIST", mail.outbox[0].body)
        self.client.post(url+"claim/")
        row.refresh_from_db()
        self.assertEqual(row.email, "")
        self.assertEqual(row.booking.reminder_email, "guest@example.com")

    @override_settings(**MAIL_SETTINGS)
    def test_visit_reminders_only_due_confirmed_once_and_after_move(self):
        item = self.booking("REMINDER", reminder_email="guest@example.com", visit_time=time(16))
        pending = self.booking("PENDING", "new", reminder_email="pending@example.com", visit_time=time(16))
        noopt = self.booking("NOOPT", visit_time=time(16))
        now = timezone.make_aware(datetime.combine(self.day, time(14,30)))
        self.assertEqual(process_guest_jobs(now=now)["reminders_sent"], 1)
        self.assertEqual(process_guest_jobs(now=now)["reminders_sent"], 0)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["guest@example.com"])
        self.assertEqual(VisitReminder.objects.count(), 1)
        item.visit_time = time(18)
        item.save(update_fields=["visit_time", "updated_at"])
        self.assertEqual(process_guest_jobs(now=now+timedelta(hours=2))["reminders_sent"], 1)
        self.assertEqual(VisitReminder.objects.count(), 2)

    @override_settings(**MAIL_SETTINGS)
    def test_failed_email_is_not_retried_blindly(self):
        row, url = self.join(reminder_email="guest@example.com")
        self.free()
        with patch("operations.guest_jobs.send_service_mail", return_value=False) as send:
            self.assertEqual(process_guest_jobs()["mail_failed"], 1)
            self.assertEqual(process_guest_jobs()["mail_failed"], 0)
            send.assert_called_once()
        row.refresh_from_db()
        self.assertEqual(row.mail_state, "failed")

    @override_settings(**MAIL_SETTINGS)
    def test_reminder_preferences_signed_and_versioned(self):
        item = self.blocker
        url = status_url(item)
        self.assertContains(self.client.get(url), "Напоминание о посещении")
        initial = version_of(item)
        self.assertEqual(self.client.post(url+"reminder/", {"action":"save", "version":initial, "email":"guest@example.com"}).status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.reminder_email, "guest@example.com")
        self.assertNotContains(self.client.get(url), "guest@example.com")
        self.assertEqual(self.client.post(url+"reminder/", {"action":"remove", "version":initial}).status_code, 409)
        self.assertEqual(self.client.post(url+"reminder/", {"action":"remove", "version":version_of(item)}).status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.reminder_email, "")

    @override_settings(**MAIL_SETTINGS)
    def test_regular_booking_opt_in_and_idempotency(self):
        data = {**self.default,"time":"16:00","mode":"scheduled","reminder_email":"guest@example.com"}
        url = reverse("create_public_request")
        def post(data):
            return self.client.post(url, json.dumps(data), content_type="application/json")
        self.assertEqual(post(data).status_code, 201)
        self.assertEqual(post(data).status_code, 200)
        self.assertEqual(post({**data, "reminder_email":"other@example.com"}).status_code, 409)
        self.assertEqual(GuestRequest.objects.get(name="PRIVATE_WAITLIST").reminder_email, "guest@example.com")


from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from django.db import connection, connections
from django.test import TransactionTestCase
from tests.test_v25 import configure


@override_settings(STORAGES=PLAIN_STATIC, REQUEST_NOTIFICATION_EMAIL="", GUEST_MAIL_ENABLED=False, PUBLIC_REQUEST_LIMIT=100)
class ConcurrentWaitlistTests(TransactionTestCase):
    def setUp(self):
        if connection.vendor == "sqlite" and connection.creation.is_in_memory_db(connection.settings_dict["NAME"]):
            self.skipTest("Use MULLER_TEST_DB to verify SQLite WAL concurrency.")
        cache.clear()
        table, day = configure()
        self.blocker = GuestRequest.objects.create(name="Blocker", phone="+79001111111", service="table",
            visit_date=day, visit_time=time(19), duration_minutes=120, guests=2, table=table, status="confirmed")
        self.table = table
        self.payload = dict(service="table", date=day.isoformat(), time="19:00", people=2,
                            duration=120, name="Waiter", phone="+79001112233", consent=True,
                            submission_key=str(uuid4()))

    def test_two_waiting_guests_can_only_claim_one_resource(self):
        def join(name, key):
            result = self.client.post(reverse("waitlist_create"),
                json.dumps({**self.payload, "name": name, "submission_key": key}), content_type="application/json")
            self.assertEqual(result.status_code, 201)
            return result.json()["status_url"]+"claim/"
        urls = [join("Guest one", self.payload["submission_key"]), join("Guest two", str(uuid4()))]
        self.blocker.status = "cancelled"
        self.blocker.save(update_fields=["status"])
        barrier = Barrier(2)
        def claim(url):
            try:
                barrier.wait(timeout=10)
                return Client().post(url).status_code
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = sorted(pool.map(claim, urls))
        self.assertEqual(outcomes, [302, 409])
        self.assertEqual(WaitlistEntry.objects.filter(status="converted").count(), 1)
        self.assertEqual(GuestRequest.objects.exclude(status="cancelled").filter(table=self.table).count(), 1)
