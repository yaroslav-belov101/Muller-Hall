"""Сверка схемы зала с рисунком: номера малых столов 61–65 и зазор между «Шар 4» и «Шар 3».
Меняются только объекты, которые остались на исходных местах: правки из редактора не затрагиваются."""
from django.db import migrations

# старый номер -> (x, y из первоначальной схемы, номер на рисунке)
RENAME = {
    "57": (590, 440, "65"), "58": (665, 435, "64"), "59": (755, 445, "62"),
    "61": (665, 345, "63"), "62": (755, 345, "61"),
}


def apply(apps, schema_editor):
    HallTable = apps.get_model("operations", "HallTable")
    found = []
    for old, (x, y, new) in RENAME.items():
        table = HallTable.objects.filter(label=old, x=x, y=y).first()
        if table:
            found.append((table, new))
    # Два прохода: номера уникальны и частично меняются местами.
    originals = {table.pk: table.label for table, _ in found}
    for table, _ in found:
        table.label = f"tmp-{table.pk}"
        table.save(update_fields=["label"])
    for table, new in found:
        table.label = originals[table.pk] if HallTable.objects.filter(label=new).exists() else new
        table.save(update_fields=["label"])
    HallTable.objects.filter(label="Шар 4", x=80, y=565).update(x=60)


class Migration(migrations.Migration):
    dependencies = [("operations", "0007_seed_hall_plan_and_permissions")]
    operations = [migrations.RunPython(apply, migrations.RunPython.noop)]
