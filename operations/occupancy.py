"""Учёт фактических интервалов по событиям смены, без реконструкции старых посещений."""
from datetime import datetime, time, timedelta, timezone as utc_timezone

from .db_transactions import operational_write
from django.utils import timezone

from .booking import CLOSED, NIGHT_HOURS, business_date
from .models import AnalyticsTracking, HallOccupancy, HallTable


def shift_cutoff(day):
    """04:00 следующего дня: незакрытая запись не растягивается на недели."""
    return timezone.make_aware(datetime.combine(day + timedelta(days=1), time(NIGHT_HOURS)),
                               timezone.get_current_timezone()).astimezone(utc_timezone.utc)


@operational_write()
def sync_occupancy(item, now=None):
    """Синхронизация после изменения состояния, переноса или объединения ресурсов.
    Вызывается в той же транзакции, что и правка заявки.
    """
    now = now or timezone.now()
    current_day = business_date(now)
    live = bool(item.visit_date == current_day and item.table_id and item.status not in CLOSED
                and item.shift_state in ("seated", "bill"))
    desired = {}
    if live:
        ids = {item.table_id, *item.extra_tables.values_list("pk", flat=True)}
        desired = {t.pk: t for t in HallTable.objects.filter(pk__in=ids, kind__in=("table", "zone"))}
    active = list(HallOccupancy.objects.select_for_update().filter(request_id=item.pk, ended_at__isnull=True))
    existing = set()
    for row in active:
        if (row.table_id in desired and row.business_day == current_day and row.service == item.service
                and row.started_at <= now < shift_cutoff(row.business_day)):
            existing.add(row.table_id)
            continue
        row.ended_at = max(row.started_at, min(now, shift_cutoff(row.business_day)))
        row.save(update_fields=["ended_at"])
    if desired.keys() - existing:
        tracking, _ = AnalyticsTracking.objects.get_or_create(pk=1, defaults={"started_at": now})
        for table_id in desired.keys() - existing:
            table = desired[table_id]
            HallOccupancy.objects.create(request=item, table=table, table_label=table.label,
                service=item.service, business_day=current_day, started_at=max(now, tracking.started_at))
