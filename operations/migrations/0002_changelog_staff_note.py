from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("operations", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="guestrequest",
            name="staff_note",
            field=models.TextField(blank=True, help_text="Видна только сотрудникам.", verbose_name="Внутренняя заметка"),
        ),
        migrations.CreateModel(
            name="ChangeLog",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("action", models.CharField(choices=[("created", "Создание"), ("updated", "Изменение"), ("status", "Смена статуса"), ("assigned", "Назначение сотрудника")], max_length=20, verbose_name="Действие")),
                ("summary", models.CharField(max_length=255, verbose_name="Описание")),
                ("changes", models.JSONField(blank=True, default=dict, verbose_name="Изменения")),
                ("ip_address", models.GenericIPAddressField(blank=True, null=True, verbose_name="IP-адрес")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="Дата и время")),
                ("actor", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="muller_change_logs", to=settings.AUTH_USER_MODEL, verbose_name="Сотрудник")),
                ("request", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="change_logs", to="operations.guestrequest", verbose_name="Заявка")),
            ],
            options={"verbose_name": "Запись журнала", "verbose_name_plural": "Журнал изменений", "ordering": ["-created_at"]},
        ),
    ]
