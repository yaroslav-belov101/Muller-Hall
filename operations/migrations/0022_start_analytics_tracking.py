from datetime import timedelta

from django.db import migrations
from django.utils import timezone


def start_tracking(apps, schema_editor):
    db = schema_editor.connection.alias
    Tracking = apps.get_model("operations", "AnalyticsTracking")
    Occupancy = apps.get_model("operations", "HallOccupancy")
    Request = apps.get_model("operations", "GuestRequest")
    now = timezone.now()
    _, created = Tracking.objects.using(db).get_or_create(pk=1, defaults={"started_at": now})
    if not created:
        return
    local = timezone.localtime(now)
    day = local.date() - timedelta(days=int(local.hour < 4))
    rows = []
    for item in Request.objects.using(db).filter(visit_date=day, table__isnull=False,
            shift_state__in=("seated", "bill")).exclude(status__in=("cancelled", "completed")).select_related("table").prefetch_related("extra_tables"):
        for table in {item.table, *item.extra_tables.all()}:
            if table.kind in ("table", "zone"):
                rows.append(Occupancy(request_id=item.pk, table_id=table.pk, table_label=table.label,
                                      business_day=day, service=item.service, started_at=now))
    Occupancy.objects.using(db).bulk_create(rows)


class Migration(migrations.Migration):
    dependencies = [("operations", "0021_analytics_occupancy")]
    operations = [migrations.RunPython(start_tracking, migrations.RunPython.noop)]
