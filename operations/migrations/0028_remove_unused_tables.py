from django.db import migrations

LABELS = ('61', '62', '63', '64', '65')


def retire_tables(apps, schema_editor):
    db = schema_editor.connection.alias
    Table = apps.get_model('operations', 'HallTable')
    Request = apps.get_model('operations', 'GuestRequest')
    ShiftTable = apps.get_model('operations', 'ShiftTable')
    Occupancy = apps.get_model('operations', 'HallOccupancy')
    for table in Table.objects.using(db).filter(label__in=LABELS):
        if (Request.objects.using(db).filter(table=table).exists()
                or Request.objects.using(db).filter(extra_tables=table).exists()
                or ShiftTable.objects.using(db).filter(table=table).exists()
                or Occupancy.objects.using(db).filter(table=table).exists()):
            Table.objects.using(db).filter(pk=table.pk).update(is_active=False, online_service='')
            ShiftTable.objects.using(db).filter(table=table, active=True).update(active=False)
        else:
            table.delete(using=db)


class Migration(migrations.Migration):
    dependencies = [('operations', '0027_archived_request_total')]
    operations = [migrations.RunPython(retire_tables)]
