# Generated for the initial Muller Hall operations schema.
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

class Migration(migrations.Migration):
    initial = True
    dependencies = [migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(
            name="GuestRequest",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("service", models.CharField(choices=[("table", "Столик"), ("bowling", "Боулинг"), ("billiards", "Бильярд"), ("banquet", "Банкет"), ("other", "Другое")], max_length=20, verbose_name="Услуга")),
                ("name", models.CharField(max_length=120, verbose_name="Имя гостя")),
                ("phone", models.CharField(max_length=32, verbose_name="Телефон")),
                ("visit_date", models.DateField(blank=True, null=True, verbose_name="Дата посещения")),
                ("visit_time", models.TimeField(blank=True, null=True, verbose_name="Время")),
                ("guests", models.PositiveSmallIntegerField(default=1, verbose_name="Количество гостей")),
                ("duration", models.CharField(blank=True, max_length=30, verbose_name="Продолжительность")),
                ("event_type", models.CharField(blank=True, max_length=80, verbose_name="Повод")),
                ("comment", models.TextField(blank=True, verbose_name="Комментарий")),
                ("status", models.CharField(choices=[("new", "Новая"), ("confirmed", "Подтверждена"), ("in_progress", "В работе"), ("completed", "Завершена"), ("cancelled", "Отменена")], default="new", max_length=20, verbose_name="Статус")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="Создана")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="Обновлена")),
                ("assigned_to", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="guest_requests", to=settings.AUTH_USER_MODEL, verbose_name="Ответственный")),
            ],
            options={"verbose_name": "Заявка", "verbose_name_plural": "Заявки", "ordering": ["-created_at"]},
        ),
    ]
