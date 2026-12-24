"""Monthly, identifier-free report over saved requests and the retention archive.

The archive has no daily or guest-level information. Use exactly its month
definition for both sources. A single UNION ALL statement sees one database
snapshot, even if a purge commits while the report is being read.
"""
from datetime import date, datetime, time
from dataclasses import dataclass
import re

from django.db.models import Count, DateField, F, Q, Sum, Value
from django.db.models.functions import Cast, Coalesce, TruncDate, TruncMonth
from django.utils import timezone

from .analytics import SERVICES, percent
from .models import ArchivedRequestTotal, GuestRequest

MAX_MONTHS = 36
MIN_MONTH = date(2000, 1, 1)
METRICS = ("records", "bookings", "completed", "guests", "cancelled", "walkins", "archived")


def shift_month(month, offset):
    year, number = divmod(month.year * 12 + month.month - 1 + offset, 12)
    return date(year, number + 1, 1)


@dataclass(frozen=True)
class MonthPeriod:
    start: date
    end: date  # inclusive first day of last calendar month
    service: str = ""

    @property
    def months(self):
        return (self.end.year - self.start.year) * 12 + self.end.month - self.start.month + 1


def parse_month_period(params, today=None):
    today = (today or timezone.localdate()).replace(day=1)
    start, end = max(MIN_MONTH, shift_month(today, -11)), today
    if "month_from" in params or "month_to" in params:
        def parse(name):
            raw = params.get(name, "")
            if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}", raw):
                raise ValueError("Укажите оба месяца в формате ГГГГ-ММ.")
            return date.fromisoformat(raw + "-01")
        try:
            start, end = parse("month_from"), parse("month_to")
        except ValueError:
            raise ValueError("Укажите оба корректных месяца в формате ГГГГ-ММ.") from None
    service = params.get("service", "")
    if service and service not in SERVICES:
        raise ValueError("Выберите услугу из списка.")
    period = MonthPeriod(start, end, service)
    if start < MIN_MONTH or end < start or end > today or period.months > MAX_MONTHS:
        raise ValueError("Выберите до 36 месяцев с 2000 года, не позже текущего месяца.")
    return period


def aggregate_buckets(period):
    finish = shift_month(period.end, 1)
    start_time, finish_time = (timezone.make_aware(datetime.combine(d, time.min)) for d in (period.start, finish))
    # Filter by indexed date fields before calculating month. The fallback is
    # calendar midnight in the venue timezone, not the 04:00 business-day boundary.
    live = GuestRequest.objects.filter(
        Q(visit_date__gte=period.start, visit_date__lt=finish) |
        Q(visit_date__isnull=True, created_at__gte=start_time, created_at__lt=finish_time)
    ).order_by()
    archive = ArchivedRequestTotal.objects.filter(month__gte=period.start, month__lt=finish).order_by()
    if period.service:
        live = live.filter(service=period.service)
        archive = archive.filter(service=period.service)
    columns = ("service", "status", "is_walkin", "bucket_month", "n", "guest_total", "source", "no_show", "guest_cancel", "staff_cancel")
    live = (live.annotate(bucket_month=Cast(TruncMonth(Coalesce("visit_date", TruncDate("created_at"))), DateField()))
            .values("service", "status", "is_walkin", "bucket_month")
            .annotate(n=Count("pk"), guest_total=Sum("guests"), source=Value("live"),
                no_show=Count("pk", filter=Q(status="cancelled", is_walkin=False, cancellation_reason="no_show")),
                guest_cancel=Count("pk", filter=Q(status="cancelled", is_walkin=False, cancellation_reason="guest")),
                staff_cancel=Count("pk", filter=Q(status="cancelled", is_walkin=False, cancellation_reason="staff")))
            .values_list(*columns))
    archive = (archive.annotate(bucket_month=F("month"), n=F("requests"),
                                guest_total=F("guests"), source=Value("archive"), no_show=F("no_show_count"),
                                guest_cancel=F("guest_cancel_count"), staff_cancel=F("staff_cancel_count"))
               .values_list(*columns))
    return live.union(archive, all=True)


def empty_totals():
    return dict.fromkeys(METRICS, 0)


def accumulate(target, status, walkin, n, guests, archived):
    target["records"] += n
    target["archived"] += n if archived else 0
    if not walkin:
        target["bookings"] += n
        if status == GuestRequest.Status.CANCELLED:
            target["cancelled"] += n
    if status == GuestRequest.Status.COMPLETED:
        target["completed"] += n
        target["guests"] += guests
        if walkin:
            target["walkins"] += n


def build_monthly_report(period, today=None):
    today = (today or timezone.localdate()).replace(day=1)
    total = empty_totals()
    months = {shift_month(period.start, i): empty_totals() for i in range(period.months)}
    services = {key: empty_totals() for key in SERVICES if not period.service or period.service == key}
    reason_keys = ("no_show", "guest_cancel", "staff_cancel", "unknown_cancel")
    reason_total = dict.fromkeys(reason_keys, 0)
    month_reasons = {k: dict.fromkeys(reason_keys, 0) for k in months}
    service_reasons = {k: dict.fromkeys(reason_keys, 0) for k in services}
    for service, status, walkin, month, n, guests, source, no_show, guest_cancel, staff_cancel in aggregate_buckets(period):
        for target in (total, months[month], services.setdefault(service, empty_totals())):
            accumulate(target, status, walkin, n, guests, source == "archive")
        if status == "cancelled" and not walkin:
            values = (no_show, guest_cancel, staff_cancel, max(0, n-no_show-guest_cancel-staff_cancel))
            for target in (reason_total, month_reasons[month], service_reasons.setdefault(service, dict.fromkeys(reason_keys, 0))):
                for key, value in zip(reason_keys, values):
                    target[key] += value
    def row(values):
        return {**values, "live": values["records"] - values["archived"],
                "cancel_rate": percent(values["cancelled"], values["bookings"])}
    maximum = max([max(v["bookings"], v["completed"]) for v in months.values()] + [1])
    return {"period": period, "totals": row(total), "cancellation_totals": reason_total,
            "months": [{"month": month, "partial": month == today, **row(values), **month_reasons[month],
                        "bookings_bar": round(values["bookings"] * 100 / maximum),
                        "completed_bar": round(values["completed"] * 100 / maximum)}
                       for month, values in months.items()],
            "services": [{"name": SERVICES.get(key, "Другая услуга"), **row(values), **service_reasons.get(key, dict.fromkeys(reason_keys, 0))}
                         for key, values in services.items()],
            "includes_current": period.end == today}
