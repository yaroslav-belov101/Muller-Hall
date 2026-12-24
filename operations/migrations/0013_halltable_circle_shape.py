from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("operations", "0012_duration_minutes_walkin_indexes")]
    operations = [
        migrations.AlterField(
            model_name="halltable",
            name="shape",
            field=models.CharField(
                choices=[("rect", "Прямоугольник"), ("diamond", "Ромб"), ("circle", "Круг")],
                default="rect", max_length=10, verbose_name="Форма",
            ),
        ),
    ]
