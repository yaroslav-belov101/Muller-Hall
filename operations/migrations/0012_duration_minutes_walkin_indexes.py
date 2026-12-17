import re

from django.db import migrations, models



def parse_minutes(text):
    """«2 часа» -> 120, «1.5 часа» -> 90. Значения вне диапазона и нечисловые отбрасываются."""
    match = re.search(r"\d+(?:[.,]\d+)?", text or "")
    if not match:
        return None
    minutes = round(float(match.group().replace(",", ".")) * 60 / 30) * 30
    return minutes if 30 <= minutes <= 480 else None


def label(minutes):
    """Копия operations.models.format_duration на момент миграции (миграции не должны зависеть от кода модели)."""
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{rest} мин"
    if rest:
        return f"{hours} ч {rest} мин"
    word = "часов" if 11 <= hours % 100 <= 14 else {1: "час", 2: "часа", 3: "часа", 4: "часа"}.get(hours % 10, "часов")
    return f"{hours} {word}"


DURATION_CHOICES = [(m, label(m)) for m in range(30, 8 * 60 + 1, 30)]


def forwards(apps, schema_editor):
    GuestRequest = apps.get_model("operations", "GuestRequest")
    for item in GuestRequest.objects.exclude(duration="").only("pk", "duration"):
        GuestRequest.objects.filter(pk=item.pk).update(duration_minutes=parse_minutes(item.duration))
    # Прежние «гости без брони» создавались с фиксированным именем и телефоном «—».
    GuestRequest.objects.filter(name="Гость без брони", phone="—").update(is_walkin=True, phone="")


def backwards(apps, schema_editor):
    GuestRequest = apps.get_model("operations", "GuestRequest")
    for item in GuestRequest.objects.exclude(duration_minutes=None).only("pk", "duration_minutes"):
        GuestRequest.objects.filter(pk=item.pk).update(duration=label(item.duration_minutes))
    GuestRequest.objects.filter(is_walkin=True, phone="").update(phone="—")


class Migration(migrations.Migration):

    dependencies = [
        ("operations", "0011_shift_and_extra_tables"),
    ]

    operations = [
        migrations.AddField(
            model_name="guestrequest",
            name="duration_minutes",
            field=models.PositiveSmallIntegerField(blank=True, choices=DURATION_CHOICES, null=True, verbose_name="Продолжительность"),
        ),
        migrations.AddField(
            model_name="guestrequest",
            name="is_walkin",
            field=models.BooleanField(default=False, help_text="Посажен в зале сотрудником; не попадает в списки заявок, счётчики и CSV.", verbose_name="Гость без брони"),
        ),
        migrations.RunPython(forwards, backwards),
        migrations.RemoveField(model_name="guestrequest", name="duration"),
        migrations.AddIndex(model_name="guestrequest", index=models.Index(fields=["visit_date", "status"], name="req_visit_status_idx")),
        migrations.AddIndex(model_name="guestrequest", index=models.Index(fields=["status", "created_at"], name="req_status_created_idx")),
        migrations.AddIndex(model_name="guestrequest", index=models.Index(fields=["created_at"], name="req_created_idx")),
        migrations.AddIndex(model_name="guestrequest", index=models.Index(fields=["table", "visit_date"], name="req_table_visit_idx")),
        migrations.AddIndex(model_name="changelog", index=models.Index(fields=["created_at"], name="log_created_idx")),
    ]
