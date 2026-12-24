"""Recover interrupted email claims without silently duplicating service mail."""
from datetime import time, timedelta

from django.db.models import F, Q
from django.utils import timezone

from .db_transactions import operational_write
from .models import VisitReminder, WaitlistEntry

STALE_AFTER = timedelta(minutes=15)
MAX_ATTEMPTS = 3
PROBLEM_STATES = ("failed", "uncertain")


def stale_filter(field, now):
    return Q(**{field: "sending"}) & (
        Q(mail_claimed_at__isnull=True) | Q(mail_claimed_at__lte=now - STALE_AFTER)
    )


def recover_stale(now=None):
    """Call only for claims past their lease; SMTP acceptance is unknowable after interruption."""
    now = now or timezone.now()
    with operational_write():
        waiting = WaitlistEntry.objects.filter(stale_filter("mail_state", now)).update(mail_state="uncertain")
        reminders = VisitReminder.objects.filter(stale_filter("state", now)).update(state="uncertain")
    return waiting + reminders


def cancel_obsolete_retries(now):
    """Retire authorized retries when the visit has changed or already started."""
    from .booking import business_date
    day = business_date(now)
    clock = timezone.localtime(now).time()
    if clock.hour < 4:
        elapsed_today = Q(visit_time__gte=time(4)) | Q(visit_time__lte=clock)
    else:
        elapsed_today = Q(visit_time__gte=time(4), visit_time__lte=clock)
    elapsed = Q(visit_date__lt=day) | (Q(visit_date=day) & elapsed_today)
    mismatch = (~Q(request__visit_date=F("visit_date")) | ~Q(request__visit_time=F("visit_time"))
                | Q(request__visit_date__isnull=True) | Q(request__visit_time__isnull=True))
    invalid = (elapsed | mismatch | ~Q(request__status="confirmed") | ~Q(request__shift_state="")
               | Q(request__is_walkin=True) | Q(request__consent_at__isnull=True)
               | Q(request__reminder_email=""))
    with operational_write():
        reminders = VisitReminder.objects.filter(state="retry").filter(invalid).update(state="cancelled")
        waiting = WaitlistEntry.objects.filter(mail_state="retry").exclude(status="waiting").update(mail_state="cancelled")
    return reminders + waiting


def claim(row, field, now):
    setattr(row, field, "sending")
    row.mail_claimed_at = now
    row.mail_attempts += 1
    row.save(update_fields=[field, "mail_claimed_at", "mail_attempts"])


def finish(row, field, state):
    # A worker whose claim was recovered/requeued must not overwrite a newer claim.
    return type(row).objects.filter(pk=row.pk, mail_claimed_at=row.mail_claimed_at,
        mail_attempts=row.mail_attempts, **{field: "sending"}).update(**{field: state})


def problem_counts(now=None):
    now = now or timezone.now()
    return {
        "failed": WaitlistEntry.objects.filter(mail_state="failed").count()
                 + VisitReminder.objects.filter(state="failed").count(),
        "uncertain": WaitlistEntry.objects.filter(Q(mail_state="uncertain") | stale_filter("mail_state", now)).count()
                    + VisitReminder.objects.filter(Q(state="uncertain") | stale_filter("state", now)).count(),
        "queued": WaitlistEntry.objects.filter(mail_state="retry").count()
                  + VisitReminder.objects.filter(state="retry").count(),
    }


def requeue(kind, pk, now=None):
    """Only explicit operator decisions; normal worker checks eligibility again."""
    from . import waitlist
    from .guest_jobs import reminder_due
    from .guest_mail import mail_enabled
    now = now or timezone.now()
    if not mail_enabled():
        raise ValueError("Гостевая почта отключена или настроена некорректно.")
    with operational_write():
        if kind == "waitlist":
            row = WaitlistEntry.objects.filter(pk=pk).first()
            field = "mail_state"
            eligible = (row and row.status == "waiting" and row.email and not waitlist.passed(row, now)
                        and waitlist.availability(row, now)[0] == "available")
        elif kind == "reminder":
            row = VisitReminder.objects.select_related("request").filter(pk=pk).first()
            field = "state"
            eligible = (row and reminder_due(row.request, now)
                        and row.visit_date == row.request.visit_date and row.visit_time == row.request.visit_time)
        else:
            raise ValueError("Неизвестный тип задачи.")
        if not eligible:
            raise ValueError("Задача больше не актуальна или не найдена.")
        if getattr(row, field) not in PROBLEM_STATES:
            raise ValueError("Повтор разрешён только для failed/uncertain.")
        if row.mail_attempts >= MAX_ATTEMPTS:
            raise ValueError("Достигнут предел попыток; свяжитесь с гостем вручную.")
        setattr(row, field, "retry")
        row.save(update_fields=[field])
