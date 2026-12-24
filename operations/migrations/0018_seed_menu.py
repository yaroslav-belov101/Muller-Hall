"""При первом обновлении импортируем исходное меню. Повторный запуск не затирает правки."""
import json
from pathlib import Path

from django.db import migrations


def seed_menu(apps, schema_editor):
    Group = apps.get_model("operations", "MenuGroup")
    Section = apps.get_model("operations", "MenuSection")
    Item = apps.get_model("operations", "MenuItem")
    db = schema_editor.connection.alias
    if Group.objects.using(db).exists():
        return
    path = Path(__file__).resolve().parent.parent / "data" / "menu.json"
    seed = json.loads(path.read_text(encoding="utf-8"))
    for gi, group in enumerate(seed["menus"], 1):
        parent = Group.objects.using(db).create(
            anchor=group["id"], title=group["title"], subtitle=group.get("subtitle", ""), position=gi * 10)
        for si, section in enumerate(group["sections"], 1):
            category = Section.objects.using(db).create(
                group=parent, anchor=section["id"], title=section["title"],
                note=section.get("note", ""), position=si * 10)
            Item.objects.using(db).bulk_create([
                Item(section=category, name=row["name"], description=row.get("desc", ""),
                     weight=row.get("weight", ""), price=row.get("price"), vegan=row.get("vegan", False),
                     position=ii * 10)
                for ii, row in enumerate(section["items"], 1)
            ])


class Migration(migrations.Migration):
    dependencies = [("operations", "0017_menu_catalog")]
    operations = [migrations.RunPython(seed_menu, migrations.RunPython.noop)]
