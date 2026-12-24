from django.db import migrations


def rename_room(apps, schema_editor):
    HallTable = apps.get_model("operations", "HallTable")
    HallTable.objects.filter(label="Р/к").update(label="Д/К", note="Детская комната")
    HallTable.objects.filter(label="РК").update(label="Д/К", note="Детская комната")
    HallTable.objects.filter(label="Д/К").update(note="Детская комната")


def reverse_rename(apps, schema_editor):
    HallTable = apps.get_model("operations", "HallTable")
    HallTable.objects.filter(label="Д/К").update(label="Р/к")


class Migration(migrations.Migration):
    dependencies = [("operations", "0014_default_round_tables")]
    operations = [migrations.RunPython(rename_room, reverse_rename)]
