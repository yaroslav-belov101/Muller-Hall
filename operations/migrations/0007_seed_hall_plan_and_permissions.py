from django.db import migrations

# (номер/название, тип, форма, x, y, ширина, высота) — перенесено с рисунка от руки.
# Номера малых столов (57–59, 61, 62) на рисунке читаются неуверенно: их можно поправить в редакторе схемы.
SEED = [
    ('40', 'table', 'rect', 50, 25, 100, 110),
    ('41', 'table', 'rect', 230, 25, 80, 100),
    ('42', 'table', 'rect', 330, 20, 85, 110),
    ('43', 'table', 'rect', 460, 25, 60, 105),
    ('44', 'table', 'rect', 585, 15, 60, 95),
    ('45', 'table', 'rect', 705, 25, 70, 80),
    ('46', 'table', 'rect', 870, 15, 60, 80),
    ('47', 'table', 'rect', 815, 155, 145, 70),
    ('48', 'table', 'rect', 845, 265, 80, 65),
    ('49', 'table', 'diamond', 95, 170, 55, 55),
    ('53', 'table', 'diamond', 200, 245, 55, 55),
    ('50', 'table', 'diamond', 295, 155, 55, 55),
    ('54', 'table', 'diamond', 345, 245, 55, 55),
    ('51', 'table', 'diamond', 445, 165, 55, 55),
    ('55', 'table', 'diamond', 505, 240, 55, 55),
    ('52', 'table', 'diamond', 565, 160, 55, 55),
    ('56', 'table', 'diamond', 650, 230, 55, 55),
    ('57', 'table', 'rect', 590, 440, 45, 45),
    ('58', 'table', 'rect', 665, 435, 45, 45),
    ('59', 'table', 'rect', 755, 445, 45, 45),
    ('61', 'table', 'rect', 665, 345, 45, 45),
    ('62', 'table', 'rect', 755, 345, 45, 45),
    ('60', 'table', 'rect', 855, 365, 95, 70),
    ('Бар', 'bar', 'rect', 20, 385, 355, 85),
    ('Шар 4', 'zone', 'rect', 80, 565, 70, 80),
    ('Шар 3', 'zone', 'rect', 150, 565, 70, 80),
    ('Шар 2', 'zone', 'rect', 270, 565, 70, 80),
    ('Шар 1', 'zone', 'rect', 365, 565, 70, 80),
    ('Д/К', 'service', 'rect', 475, 555, 100, 100),
    ('VIP', 'zone', 'rect', 670, 555, 130, 120),
    ('Банкет', 'zone', 'rect', 855, 540, 110, 130),
]

HALL_PERMS = [
    ("view_halltable", "Can view Стол зала"),
    ("add_halltable", "Can add Стол зала"),
    ("change_halltable", "Can change Стол зала"),
    ("delete_halltable", "Can delete Стол зала"),
]
GROUP_PERMS = {
    "Администратор": ["view_halltable", "add_halltable", "change_halltable", "delete_halltable"],
    "Оператор": ["view_halltable"],
    "Наблюдатель": ["view_halltable"],
}


def seed(apps, schema_editor):
    HallTable = apps.get_model("operations", "HallTable")
    if HallTable.objects.exists():
        return
    HallTable.objects.bulk_create(
        HallTable(label=label, kind=kind, shape=shape, x=x, y=y, w=w, h=h)
        for label, kind, shape, x, y, w, h in SEED
    )


def grant_permissions(apps, schema_editor):
    """Существующим группам выдаём права на схему зала (новые группы получат их в post_migrate)."""
    ContentType = apps.get_model("contenttypes", "ContentType")
    Permission = apps.get_model("auth", "Permission")
    Group = apps.get_model("auth", "Group")
    content_type, _ = ContentType.objects.get_or_create(app_label="operations", model="halltable")
    perms = {}
    for codename, name in HALL_PERMS:
        perms[codename], _ = Permission.objects.get_or_create(
            content_type=content_type, codename=codename, defaults={"name": name})
    for group_name, codenames in GROUP_PERMS.items():
        group = Group.objects.filter(name=group_name).first()
        if group:
            group.permissions.add(*[perms[c] for c in codenames])


class Migration(migrations.Migration):

    dependencies = [
        ("operations", "0006_halltable_and_request_table"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
        migrations.RunPython(grant_permissions, migrations.RunPython.noop),
    ]
