"""Regression tests for bounded email recovery and privacy-safe diagnostics."""
from datetime import datetime, time, timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command, CommandError
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from operations import mail_delivery
from operations.guest_jobs import process_guest_jobs
from operations.models import GuestRequest, VisitReminder, WaitlistEntry
from tests.test_v34 import MAIL_SETTINGS


@override_settings(**MAIL_SETTINGS)
class MailRecoveryTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.business_now = timezone.make_aware(datetime.combine(timezone.localdate() + timedelta(days=2), time(14)))
        self.wait = WaitlistEntry.objects.create(key=uuid4(), fingerprint="x"*64, service="table",
            visit_date=self.business_now.date(), visit_time=time(19), guests=2, duration_minutes=120,
            email="private-guest@example.com", name="PRIVATE NAME", phone="PRIVATE PHONE", consent_at=self.now)
        self.booking = GuestRequest.objects.create(name="PRIVATE REMINDER", phone="+79001110000",
            service="table", guests=2, status="confirmed", visit_date=self.business_now.date(),
            visit_time=time(15), duration_minutes=120, reminder_email="private-reminder@example.com",
            consent_at=self.now)

    def test_stale_claim_recovered_no_automatic_send(self):
        mail_delivery.claim(self.wait, "mail_state", self.now - timedelta(minutes=16))
        receipt = VisitReminder.objects.create(request=self.booking, visit_date=self.booking.visit_date,
                                              visit_time=self.booking.visit_time)
        mail_delivery.claim(receipt, "state", self.now - timedelta(minutes=16))
        with patch("operations.waitlist.availability", return_value=("available", None)), \
             patch("operations.guest_jobs.send_service_mail") as send:
            result = process_guest_jobs(now=self.business_now)
            self.assertEqual(result["mail_uncertain"], 2)
            send.assert_not_called()
        self.wait.refresh_from_db()
        receipt.refresh_from_db()
        self.assertEqual(self.wait.mail_state, "uncertain")
        self.assertEqual(receipt.state, "uncertain")
        self.assertEqual(mail_delivery.problem_counts()["uncertain"], 2)

    def test_fresh_claim_not_recovered(self):
        mail_delivery.claim(self.wait, "mail_state", self.now - timedelta(minutes=2))
        self.assertEqual(mail_delivery.recover_stale(self.now), 0)
        self.wait.refresh_from_db()
        self.assertEqual(self.wait.mail_state, "sending")

    def test_late_worker_cannot_overwrite_recovered_claim(self):
        mail_delivery.claim(self.wait, "mail_state", self.now - timedelta(minutes=20))
        mail_delivery.recover_stale(self.now)
        with patch("operations.waitlist.availability", return_value=("available", None)):
            mail_delivery.requeue("waitlist", self.wait.pk, self.business_now)
        newer = WaitlistEntry.objects.get(pk=self.wait.pk)
        mail_delivery.claim(newer, "mail_state", self.now)
        self.assertEqual(mail_delivery.finish(self.wait, "mail_state", "sent"), 0)
        self.assertEqual(mail_delivery.finish(newer, "mail_state", "sent"), 1)
        newer.refresh_from_db()
        self.assertEqual((newer.mail_state, newer.mail_attempts), ("sent", 2))

    def test_command_requires_explicit_ack_and_diagnostics_hide_contacts(self):
        mail_delivery.claim(self.wait, "mail_state", self.now)
        mail_delivery.finish(self.wait, "mail_state", "failed")
        out = StringIO()
        call_command("mail_jobs", stdout=out)
        self.assertIn(str(self.wait.pk), out.getvalue())
        self.assertNotIn("PRIVATE", out.getvalue())
        self.assertNotIn("@example.com", out.getvalue())
        with self.assertRaises(CommandError):
            call_command("mail_jobs", "--retry", "waitlist", str(self.wait.pk))
        with patch("operations.waitlist.availability", return_value=("available", None)):
            call_command("mail_jobs", "--retry", "waitlist", str(self.wait.pk), "--ack-possible-duplicate", stdout=out)
        self.wait.refresh_from_db()
        self.assertEqual(self.wait.mail_state, "retry")

    def test_waitlist_retry_checks_availability_and_sends_once(self):
        self.booking.status = "cancelled"
        self.booking.save(update_fields=["status"])
        self.wait.mail_state = "failed"
        self.wait.mail_attempts = 1
        self.wait.save()
        with patch("operations.waitlist.availability", return_value=("available", None)):
            mail_delivery.requeue("waitlist", self.wait.pk, self.business_now)
        with patch("operations.waitlist.availability", return_value=("unavailable", None)), \
             patch("operations.guest_jobs.send_service_mail") as send:
            process_guest_jobs(now=self.business_now)
            send.assert_not_called()
        with patch("operations.waitlist.availability", return_value=("available", None)), \
             patch("operations.guest_jobs.send_service_mail", return_value=True) as send:
            self.assertEqual(process_guest_jobs(now=self.business_now)["waitlist_sent"], 1)
            self.assertEqual(process_guest_jobs(now=self.business_now)["waitlist_sent"], 0)
            send.assert_called_once()
        self.wait.refresh_from_db()
        self.assertEqual((self.wait.mail_state, self.wait.mail_attempts), ("sent", 2))

    def test_reminder_retry_and_no_repeat(self):
        receipt = VisitReminder.objects.create(request=self.booking, visit_date=self.booking.visit_date,
            visit_time=self.booking.visit_time, state="failed", mail_attempts=1)
        mail_delivery.requeue("reminder", receipt.pk, self.business_now)
        with patch("operations.waitlist.availability", return_value=("unavailable", None)), \
             patch("operations.guest_jobs.send_service_mail", return_value=True) as send:
            self.assertEqual(process_guest_jobs(now=self.business_now)["reminders_sent"], 1)
            self.assertEqual(process_guest_jobs(now=self.business_now)["reminders_sent"], 0)
            send.assert_called_once()
        receipt.refresh_from_db()
        self.assertEqual((receipt.state, receipt.mail_attempts), ("sent", 2))

    def test_old_reminder_after_move_is_not_requeued(self):
        receipt = VisitReminder.objects.create(request=self.booking, visit_date=self.booking.visit_date,
            visit_time=time(16), state="failed", mail_attempts=1)
        with self.assertRaises(ValueError):
            mail_delivery.requeue("reminder", receipt.pk, self.business_now)

    def test_attempt_cap_and_cancelled_waitlist(self):
        self.wait.mail_state = "failed"
        self.wait.mail_attempts = mail_delivery.MAX_ATTEMPTS
        self.wait.save()
        with patch("operations.waitlist.availability", return_value=("available", None)):
            with self.assertRaises(ValueError):
                mail_delivery.requeue("waitlist", self.wait.pk, self.business_now)
        self.wait.status = "cancelled"
        self.wait.mail_attempts = 1
        self.wait.save()
        with self.assertRaises(ValueError):
            mail_delivery.requeue("waitlist", self.wait.pk, self.business_now)

    def test_queued_retry_is_cancelled_after_booking_moves(self):
        receipt = VisitReminder.objects.create(request=self.booking, visit_date=self.booking.visit_date,
            visit_time=self.booking.visit_time, state="failed", mail_attempts=1)
        mail_delivery.requeue("reminder", receipt.pk, self.business_now)
        self.booking.visit_time = time(18)
        self.booking.save(update_fields=["visit_time"])
        self.assertEqual(mail_delivery.cancel_obsolete_retries(self.business_now), 1)
        receipt.refresh_from_db()
        self.assertEqual(receipt.state, "cancelled")

    def test_queued_retry_is_cancelled_after_visit_time(self):
        receipt = VisitReminder.objects.create(request=self.booking, visit_date=self.booking.visit_date,
            visit_time=self.booking.visit_time, state="retry", mail_attempts=1)
        self.assertEqual(mail_delivery.cancel_obsolete_retries(self.business_now + timedelta(hours=2)), 1)
        receipt.refresh_from_db()
        self.assertEqual(receipt.state, "cancelled")


@override_settings(**MAIL_SETTINGS)
class ConcurrentMailRecoveryTests(TransactionTestCase):
    def test_two_workers_claim_same_visits_once(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import close_old_connections, connection
        if connection.vendor == "sqlite" and str(connection.settings_dict["NAME"]).startswith("file:memorydb"):
            self.skipTest("Use file-backed SQLite with MULLER_TEST_DB")
        now = timezone.make_aware(datetime.combine(timezone.localdate() + timedelta(days=2), time(14)))
        WaitlistEntry.objects.create(key=uuid4(), fingerprint="x"*64, service="table", visit_date=now.date(),
            visit_time=time(19), guests=2, duration_minutes=120, email="waiting@example.com", consent_at=timezone.now())
        GuestRequest.objects.create(name="fixture", phone="+79001110000", service="table", guests=2,
            visit_date=now.date(), visit_time=time(15), duration_minutes=120, status="confirmed",
            reminder_email="reminder@example.com", consent_at=timezone.now())
        barrier = Barrier(2)

        def worker():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return process_guest_jobs(now=now)
            finally:
                close_old_connections()

        with patch("operations.waitlist.availability", return_value=("available", None)), \
             patch("operations.guest_jobs.send_service_mail", return_value=True) as send:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: worker(), range(2)))
        self.assertEqual(sum(r["waitlist_sent"] for r in results), 1)
        self.assertEqual(sum(r["reminders_sent"] for r in results), 1)
        self.assertCountEqual([c.args[0] for c in send.call_args_list], ["waiting@example.com", "reminder@example.com"])
        self.assertEqual(WaitlistEntry.objects.get().mail_attempts, 1)
        self.assertEqual(VisitReminder.objects.get().mail_attempts, 1)
