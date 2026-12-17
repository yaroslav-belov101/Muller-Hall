from django.db import migrations, models


def classify_restaurant_tables(apps, schema_editor):
    HallTable = apps.get_model("operations", "HallTable")
    # Только известные номерные столы исходного плана. Не предполагаем
    # вместимость, назначение зон «Шар» и пользовательских объектов.
    HallTable.objects.filter(kind="table", label__in=[str(n) for n in range(40, 66)],
                             online_service="").update(online_service="table")


class Migration(migrations.Migration):
    dependencies = [("operations", "0015_child_room_label")]
    operations = [
        migrations.AddField(
            model_name="halltable", name="online_service",
            field=models.CharField(blank=True, default="", max_length=20, verbose_name="Услуга онлайн-подбора",
                choices=[("table", "Ресторан"), ("bowling", "Боулинг"), ("billiards", "Бильярд")],
                help_text="Пустое значение — не участвует в онлайн-подборе."),
        ),
        migrations.RunPython(classify_restaurant_tables, migrations.RunPython.noop),
    ]
