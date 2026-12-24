"""Bounded periodic guest jobs. No web request waits for guest email delivery."""
from datetime import timedelta

from .db_transactions import operational_write
from django.db.models import Exists, F, OuterRef
from django.utils import timezone

from .booking import booking_interval, business_date
from .guest_mail import absolute_link, mail_enabled, send_service_mail
from .models import GuestRequest, VisitReminder, WaitlistEntry
from . import waitlist, mail_delivery


def visit_delta(item, now):
    interval = booking_interval(item)
    return interval[0] - timezone.localtime(now).replace(tzinfo=None) if interval else None


def reminder_due(item, now):
    delta = visit_delta(item, now)
    return (item.status == "confirmed" and not item.shift_state and not item.is_walkin
            and item.consent_at and item.reminder_email and delta is not None
            and timedelta(0) < delta <= timedelta(hours=2))


def process_guest_jobs(limit=100, now=None):
    now = now or timezone.now()
    counts = dict(checked=0, expired=0, available=0, waitlist_sent=0, reminders_sent=0, mail_failed=0, mail_uncertain=mail_delivery.recover_stale(),
                  mail_cancelled=mail_delivery.cancel_obsolete_retries(now))
    # Round-robin scan prevents unavailable entries at the front from starving later entries.
    keys = list(WaitlistEntry.objects.filter(status=WaitlistEntry.Status.WAITING)
                .order_by(F("checked_at").asc(nulls_first=True), "created_at", "key")
                .values_list("pk", flat=True)[:limit])
    for key in keys:
        email = ""
        with operational_write():
            item = WaitlistEntry.objects.select_for_update().filter(pk=key, status=WaitlistEntry.Status.WAITING).first()
            if not item:
                continue
            counts["checked"] += 1
            if waitlist.passed(item, now):
                waitlist.finish(item, WaitlistEntry.Status.EXPIRED)
                counts["expired"] += 1
                continue
            current, _ = waitlist.availability(item, now)
            item.checked_at = now
            item.available_at = (item.available_at or now) if current == "available" else None
            if current == "available":
                counts["available"] += 1
                if (mail_enabled() and item.email and item.mail_state in ("", "retry")
                        and item.mail_attempts < mail_delivery.MAX_ATTEMPTS):
                    mail_delivery.claim(item, "mail_state", timezone.now())
                    email = item.email
            item.save(update_fields=["checked_at", "available_at", "mail_state"])
        if email:
            # A cancellation/claim between scan and delivery can make this obsolete.
            still_waiting = WaitlistEntry.objects.filter(pk=key, status="waiting", email=email, mail_state="sending",
                mail_claimed_at=item.mail_claimed_at, mail_attempts=item.mail_attempts).exists()
            delivered = still_waiting and send_service_mail(email, "Muller Hall: появилось время",
                "Запрошенное время стало доступным при последней проверке. Это не бронь. "
                "Откройте сохранённую при отправке приватную ссылку, чтобы проверить доступность. Сайт: " + absolute_link("/"))
            mail_delivery.finish(item, "mail_state", "sent" if delivered else "failed")
            counts["waitlist_sent" if delivered else "mail_failed"] += 1

    if not mail_enabled():
        return counts
    day = business_date(now)
    sent_for_visit = VisitReminder.objects.filter(request_id=OuterRef("pk"), visit_date=OuterRef("visit_date"),
                                                  visit_time=OuterRef("visit_time")).exclude(state="retry")
    # Business date can be yesterday at night; next day covers the morning opening.
    bookings = (GuestRequest.objects.filter(status="confirmed", is_walkin=False, consent_at__isnull=False,
                shift_state="", visit_date__range=(day, day + timedelta(days=1)), visit_time__isnull=False)
                .exclude(reminder_email="").annotate(already_claimed=Exists(sent_for_visit))
                .filter(already_claimed=False).order_by("visit_date", "visit_time", "pk"))
    # Only due visits count against the bound; avoid starving tonight behind not-due nighttime visits.
    due_ids = []
    for item in bookings.iterator(chunk_size=200):
        if reminder_due(item, now):
            due_ids.append(item.pk)
            if len(due_ids) >= limit:
                break
    for pk in due_ids:
        with operational_write():
            item = GuestRequest.objects.select_for_update().filter(pk=pk).first()
            if not item or not reminder_due(item, now):
                continue
            receipt, created = VisitReminder.objects.get_or_create(request=item, visit_date=item.visit_date,
                                                                    visit_time=item.visit_time)
            if (not created and receipt.state != "retry") or receipt.mail_attempts >= mail_delivery.MAX_ATTEMPTS:
                continue
            mail_delivery.claim(receipt, "state", timezone.now())
            email = item.reminder_email
            interval = booking_interval(item)
            caption = interval[0].strftime("%d.%m.%Y в %H:%M")
        current = GuestRequest.objects.filter(pk=pk, status="confirmed", shift_state="", reminder_email=email,
                                              visit_date=receipt.visit_date, visit_time=receipt.visit_time, consent_at__isnull=False,
                                              is_walkin=False).exists()
        current = current and VisitReminder.objects.filter(pk=receipt.pk, state="sending",
            mail_claimed_at=receipt.mail_claimed_at, mail_attempts=receipt.mail_attempts).exists()
        delivered = current and send_service_mail(email, "Muller Hall: напоминание о визите",
            f"Ваш подтверждённый визит запланирован на {caption} (местное время).\n"
            "Проверьте актуальный статус по сохранённой приватной ссылке. Сайт: " + absolute_link("/"))
        mail_delivery.finish(receipt, "state", "sent" if delivered else "failed")
        counts["reminders_sent" if delivered else "mail_failed"] += 1
    return counts
