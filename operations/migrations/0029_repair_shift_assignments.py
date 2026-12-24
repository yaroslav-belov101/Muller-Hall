from django.db import migrations
from django.utils import timezone


POSITIONS = {"Главный администратор", "Администратор", "Бармен", "Официант"}


def repair(apps, schema_editor):
    alias = schema_editor.connection.alias
    Shift = apps.get_model("operations", "StaffShift")
    Assignment = apps.get_model("operations", "ShiftTable")
    assignments = Assignment.objects.using(alias)
    now = timezone.now()
    for shift in Shift.objects.using(alias).filter(ended_at__isnull=True).select_related("employee"):
        user = shift.employee
        positions = set(user.groups.using(alias).filter(name__in=POSITIONS).values_list("name", flat=True))
        valid = user.is_active and user.is_staff and (user.is_superuser or len(positions) == 1)
        is_waiter = valid and not user.is_superuser and positions == {"Официант"}
        active = assignments.filter(shift_id=shift.pk, active=True)
        if not valid or (not is_waiter and active.exists()):
            active.update(active=False)
            Shift.objects.using(alias).filter(pk=shift.pk).update(ended_at=now)
    assignments.filter(active=True, shift__ended_at__isnull=False).update(active=False)
    assignments.filter(active=True, table__is_active=False).update(active=False)
    assignments.exclude(table__kind__in=["table", "zone"]).filter(active=True).update(active=False)


class Migration(migrations.Migration):
    dependencies = [("operations", "0028_remove_unused_tables")]
    operations = [migrations.RunPython(repair, migrations.RunPython.noop)]
