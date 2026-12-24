"""Populate search derivatives without modifying original contact values or card links."""
import unicodedata
from django.db import migrations, models


def backfill(apps, schema_editor):
    Request = apps.get_model("operations", "GuestRequest")
    database = schema_editor.connection.alias
    batch = []
    for row in Request.objects.using(database).only("pk", "name", "phone", "is_walkin").iterator(chunk_size=500):
        if not row.is_walkin:
            row.crm_name_search = " ".join(unicodedata.normalize("NFKC", row.name or "").casefold().replace("ё", "е").split())[:480]
            row.crm_phone_search = "".join(str(unicodedata.decimal(c)) for c in row.phone or "" if c.isdecimal())[:32]
            batch.append(row)
        if len(batch) == 500:
            Request.objects.using(database).bulk_update(batch, ["crm_name_search", "crm_phone_search"], batch_size=250)
            batch.clear()
    if batch:
        Request.objects.using(database).bulk_update(batch, ["crm_name_search", "crm_phone_search"], batch_size=250)


class Migration(migrations.Migration):
    dependencies = [("operations", "0035_cancellation_reporting")]
    operations = [
        migrations.AddField(model_name="customer", name="preferred_seating", field=models.CharField(
            "Предпочтение по размещению", max_length=12, choices=[("window", "У окна"), ("quiet", "В тихой части зала"), ("center", "В центральной части зала")], blank=True, default="")),
        migrations.AddField(model_name="customer", name="preferred_service", field=models.CharField(
            "Предпочитаемая услуга", max_length=20, choices=[("table", "Столик"), ("bowling", "Боулинг"), ("billiards", "Бильярд"), ("banquet", "Банкет"), ("other", "Другое")], blank=True, default="")),
        migrations.AddField(model_name="guestrequest", name="crm_name_search", field=models.CharField(max_length=480, blank=True, default="", editable=False, db_index=True)),
        migrations.AddField(model_name="guestrequest", name="crm_phone_search", field=models.CharField(max_length=32, blank=True, default="", editable=False)),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
