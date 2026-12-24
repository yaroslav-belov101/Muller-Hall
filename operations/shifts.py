"""Transactional shift lifecycle and resource assignments."""
from .db_transactions import operational_write
from django.utils import timezone

from .models import ShiftTable, StaffShift
from .roles import ADMIN, BARTENDER, CHIEF, WAITER, staff_role
from .staff_notices import notify_employee


def assigned_resource_ids(user):
    """Only active, serviceable resources in an open shift."""
    return set(ShiftTable.objects.filter(
        shift__employee=user, shift__ended_at__isnull=True, active=True,
        table__is_active=True, table__kind__in=("table", "zone"),
    ).values_list("table_id", flat=True))


def may_close_shift(actor, employee):
    if actor.pk == employee.pk:
        return True
    if employee.is_superuser:
        return actor.is_superuser
    role = staff_role(actor)
    return role == CHIEF or (role == ADMIN and staff_role(employee) in (WAITER, BARTENDER, None))


def close_shift(shift, *, now=None):
    """Call in a transaction after locking the shift. Preserve assignment history."""
    if shift.ended_at is not None:
        return False
    shift.assignments.filter(active=True).update(active=False)
    shift.ended_at = now or timezone.now()
    shift.save(update_fields=["ended_at"])
    return True


@operational_write()
def close_employee_shifts(employee):
    """Used when an employee loses access or changes position."""
    count = sum(close_shift(shift) for shift in StaffShift.objects.select_for_update().filter(
        employee=employee, ended_at__isnull=True))
    if count:
        notify_employee(employee.pk, "Ваша смена закрыта из-за изменения должности или доступа.")
    return count


def release_unavailable_resource(table):
    """Preserve old assignments if a hall object is hidden or made non-serviceable."""
    if not table.is_active or not table.is_bookable:
        active = ShiftTable.objects.filter(table=table, active=True)
        recipients = list(active.values_list("shift__employee_id", flat=True))
        active.update(active=False)
        for recipient in recipients:
            notify_employee(recipient, f"Назначение «{table.label}» снято: объект недоступен на схеме.")
