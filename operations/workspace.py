from .db_transactions import operational_write
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.db.models import Prefetch
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from .booking import business_date
from .models import ChangeLog, StaffShift, ShiftTable, HallTable
from .roles import staff_role, CHIEF, ADMIN, WAITER, BARTENDER
from .shifts import close_shift, may_close_shift
from .staff_notices import notify_employee
from .staff_planning import personal_plan, duration_text
from .workplace_data import waiter_workspace, manager_workspace, bartender_workspace, chief_workspace
from .request_common import log_change, safe_pk


class ShiftError(Exception):
    pass


def audit(request, summary):
    log_change(request, None, ChangeLog.Action.UPDATED, summary[:255])


def id_set(raw_values):
    if not raw_values or len(raw_values) > 500:
        raise ShiftError("Выберите от одного до 500 объектов.")
    values = {safe_pk(value) for value in raw_values}
    if None in values:
        raise ShiftError("Некорректное назначение.")
    return values


def active_waiter(shift):
    return shift.ended_at is None and staff_role(shift.employee) == WAITER


def check_target(shift):
    if not active_waiter(shift):
        raise ShiftError("Назначения возможны только для открытой смены активного официанта.")


def transfer_all(request, *, exact=True):
    """Move all displayed assignments or a validated selected subset atomically."""
    source_id = safe_pk(request.POST.get("source_shift"))
    target_id = safe_pk(request.POST.get("shift"))
    if not source_id or not target_id or source_id == target_id:
        raise ShiftError("Выберите другого официанта.")
    expected = id_set(request.POST.getlist("assignment"))
    locked = {s.pk: s for s in StaffShift.objects.select_for_update().filter(
        pk__in=[source_id, target_id], ended_at__isnull=True).order_by("pk")}
    if source_id not in locked or target_id not in locked:
        raise ShiftError("Смена уже закрыта. Обновите рабочее место.")
    source, target = locked[source_id], locked[target_id]
    check_target(target)
    current = list(ShiftTable.objects.select_for_update().filter(
        shift=source, active=True).order_by("pk"))
    current_ids = {a.pk for a in current}
    if not expected.issubset(current_ids) or (exact and current_ids != expected):
        raise ShiftError("Список столов уже изменился. Обновите рабочее место.")
    current = [a for a in current if a.pk in expected]
    tables = list(HallTable.objects.select_for_update().filter(pk__in=[a.table_id for a in current]).order_by("pk"))
    if len(tables) != len(current) or any(not t.is_active or not t.is_bookable for t in tables):
        raise ShiftError("Сначала снимите назначения скрытых или служебных объектов.")
    ShiftTable.objects.filter(pk__in=expected).update(active=False)
    ShiftTable.objects.bulk_create([ShiftTable(shift=target, table_id=a.table_id) for a in current])
    count = len(current)
    audit(request, f"Переданы назначения ({count}) со смены №{source.pk} в смену №{target.pk}")
    notify_employee(source.employee_id, f"Ваши столы и зоны переданы другому официанту ({count}).")
    notify_employee(target.employee_id, f"Вам переданы столы и зоны другой смены ({count}). Проверьте рабочее место.")
    messages.success(request, f"Передано объектов: {count}.")


def assign_many(request, shift):
    check_target(shift)
    ids = id_set(request.POST.getlist("table"))
    tables = list(HallTable.objects.select_for_update().filter(pk__in=ids).order_by("pk"))
    if len(tables) != len(ids) or any(not t.is_active or not t.is_bookable for t in tables):
        raise ShiftError("Один из выбранных объектов недоступен. Назначения не изменены.")
    existing = {a.table_id: a for a in ShiftTable.objects.select_for_update().filter(table_id__in=ids, active=True)}
    if any(a.shift_id != shift.pk for a in existing.values()):
        raise ShiftError("Некоторые столы уже закреплены. Никаких изменений не сделано.")
    new = [t for t in tables if t.pk not in existing]
    if new:
        ShiftTable.objects.bulk_create([ShiftTable(shift=shift, table=t) for t in new])
        audit(request, f"За сменой №{shift.pk} закреплено объектов: {len(new)}")
        notify_employee(shift.employee_id, f"Вам назначены новые столы и зоны ({len(new)}). Проверьте рабочее место.")
        messages.success(request, f"Закреплено объектов: {len(new)}.")


def change_shift(request):
    action = request.POST.get("action")
    with operational_write():
        # Recheck the actor under the write transaction (v32 role changes close shifts).
        actor = get_object_or_404(get_user_model().objects.select_for_update(), pk=request.user.pk)
        role = staff_role(actor)
        if not role:
            raise PermissionDenied
        manager = role in (CHIEF, ADMIN)
        if action == "open":
            shift, created = StaffShift.objects.get_or_create(employee=actor, ended_at=None)
            if created:
                audit(request, f"Открыта смена №{shift.pk}")
                messages.success(request, "Смена открыта.")
            return
        if action == "close":
            shift = StaffShift.objects.select_for_update().filter(employee=actor, ended_at=None).first()
            if shift and close_shift(shift):
                audit(request, f"Закрыта смена №{shift.pk}")
                messages.success(request, "Смена закрыта; назначения освобождены.")
            return
        if not manager or action not in ("force_close", "assign", "assign_many", "release", "transfer", "transfer_all", "transfer_selected"):
            raise PermissionDenied
        if action in ("transfer_all", "transfer_selected"):
            transfer_all(request, exact=action == "transfer_all")
            return
        shift = get_object_or_404(StaffShift.objects.select_for_update(), pk=safe_pk(request.POST.get("shift")), ended_at=None)
        if action == "force_close":
            if not may_close_shift(actor, shift.employee):
                raise PermissionDenied
            close_shift(shift)
            audit(request, f"Принудительно закрыта смена №{shift.pk}")
            if actor.pk != shift.employee_id:
                notify_employee(shift.employee_id, "Ваша смена закрыта администратором. Назначения освобождены.")
            messages.success(request, "Смена закрыта; назначения освобождены.")
            return
        if action == "assign_many":
            assign_many(request, shift)
            return

        table = get_object_or_404(HallTable.objects.select_for_update(), pk=safe_pk(request.POST.get("table")))
        current = ShiftTable.objects.select_for_update().filter(table=table, active=True).first()
        if action == "release":
            if current and current.shift_id == shift.pk:
                if request.POST.get("assignment") and safe_pk(request.POST.get("assignment")) != current.pk:
                    raise ShiftError("Это назначение уже изменилось. Обновите рабочее место.")
                current.active = False
                current.save(update_fields=["active"])
                audit(request, f"Стол «{table.label}» снят со смены №{shift.pk}")
                notify_employee(shift.employee_id, f"Со смены снято назначение: «{table.label}».")
                messages.success(request, "Назначение снято.")
            return

        check_target(shift)
        if not table.is_active or not table.is_bookable:
            raise ShiftError("Этот объект нельзя назначить.")
        if action == "assign":
            if current and current.shift_id != shift.pk:
                raise ShiftError("Стол уже закреплён. Используйте передачу стола.")
            if not current:
                ShiftTable.objects.create(shift=shift, table=table)
                audit(request, f"Стол «{table.label}» закреплён за сменой №{shift.pk}")
                notify_employee(shift.employee_id, f"Вам закреплён стол или зона «{table.label}».")
                messages.success(request, "Стол закреплён.")
        else:
            expected = safe_pk(request.POST.get("assignment"))
            if not current or current.pk != expected:
                raise ShiftError("Назначение уже изменилось. Обновите страницу.")
            if current.shift_id == shift.pk:
                raise ShiftError("Стол уже закреплён за этим официантом.")
            old, old_employee = current.shift_id, current.shift.employee_id
            current.active = False
            current.save(update_fields=["active"])
            ShiftTable.objects.create(shift=shift, table=table)
            audit(request, f"Стол «{table.label}» передан со смены №{old} в смену №{shift.pk}")
            notify_employee(old_employee, f"Стол или зона «{table.label}» переданы другому официанту.")
            notify_employee(shift.employee_id, f"Вам передан стол или зона «{table.label}».")
            messages.success(request, "Стол передан другому официанту.")


def with_duration(row):
    seconds = max(0, int((row.ended_at - row.started_at).total_seconds()))
    hours, minutes = divmod(seconds // 60, 60)
    row.shift_duration = f"{hours} ч {minutes:02d} мин"
    return row


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def workspace(request):
    role = staff_role(request.user)
    if not role:
        raise PermissionDenied
    manager = role in (CHIEF, ADMIN)
    if request.method == "POST":
        try:
            change_shift(request)
        except IntegrityError:
            messages.error(request, "Стол или смена уже изменены. Обновите страницу.")
        except ShiftError as exc:
            messages.error(request, str(exc))
        return redirect("workspace")

    shift = StaffShift.objects.filter(employee=request.user, ended_at=None).first()
    shifts = list(StaffShift.objects.filter(ended_at=None).select_related("employee").prefetch_related(
        Prefetch("assignments", queryset=ShiftTable.objects.filter(active=True).select_related("table"),
                 to_attr="active_assignments")).order_by("started_at")) if manager else []
    now = timezone.now()
    day = business_date(now)
    for row in shifts:
        row.can_close = may_close_shift(request.user, row.employee)
        row.position = staff_role(row.employee)
        row.overdue = now - row.started_at >= timedelta(hours=16)
    waiter_shifts = [s for s in shifts if s.position == WAITER]
    assigned_ids = set(ShiftTable.objects.filter(active=True).values_list("table_id", flat=True)) if manager else set()
    history = StaffShift.objects.filter(ended_at__isnull=False).select_related("employee")
    if not manager:
        history = history.filter(employee=request.user)
    assignments = list(shift.assignments.filter(active=True, table__is_active=True,
        table__kind__in=["table", "zone"]).select_related("table").order_by("table__label")) if shift and role == WAITER else []
    context = {
        "role": role, "manager": manager, "shift": shift, "shifts": shifts,
        "waiter_shifts": waiter_shifts, "assignments": assignments,
        "tables": list(HallTable.objects.filter(is_active=True, kind__in=["table", "zone"]).exclude(pk__in=assigned_ids).order_by("label")) if manager else [],
        "history": [with_duration(row) for row in history.order_by("-ended_at")[:5]],
        "business_day": day, "personal_plan": personal_plan(request.user, now),
        "open_duration": duration_text((now - shift.started_at).total_seconds()) if shift else None,
    }
    if manager:
        context.update(manager_workspace(shifts, day))
        if role == CHIEF:
            context.update(chief_workspace(day))
    elif role == WAITER:
        context.update(waiter_workspace(request, now, assignments))
    elif role == BARTENDER:
        context.update(bartender_workspace(request))
    return render(request, "operations/workspace.html", context)


@login_required
@never_cache
@require_GET
def shift_history(request):
    role = staff_role(request.user)
    if not role:
        raise PermissionDenied
    manager = role in (CHIEF, ADMIN)
    history = StaffShift.objects.filter(ended_at__isnull=False).select_related("employee")
    employees = get_user_model().objects.filter(work_shifts__ended_at__isnull=False).distinct().order_by("username") if manager else []
    employee_id = safe_pk(request.GET.get("employee")) if manager else None
    if not manager:
        history = history.filter(employee=request.user)
    elif employee_id:
        history = history.filter(employee_id=employee_id)
    date_from, date_to = request.GET.get("date_from", ""), request.GET.get("date_to", "")
    try:
        start = parse_date(date_from) if date_from else None
        end = parse_date(date_to) if date_to else None
        if (date_from and not start) or (date_to and not end) or (start and end and start > end):
            raise ValueError
        if start:
            history = history.filter(started_at__date__gte=start)
        if end:
            history = history.filter(started_at__date__lte=end)
    except ValueError:
        return render(request, "operations/shift_history.html", {
            "manager": manager, "employees": employees, "employee_id": employee_id,
            "date_from": date_from, "date_to": date_to, "error": "Проверьте диапазон дат.",
        }, status=400)
    page = Paginator(history.order_by("-ended_at", "-pk"), 25).get_page(request.GET.get("page"))
    for row in page:
        with_duration(row)
    query = request.GET.copy()
    query.pop("page", None)
    if not manager:
        query.pop("employee", None)
    return render(request, "operations/shift_history.html", {
        "manager": manager, "employees": employees, "employee_id": employee_id,
        "date_from": date_from, "date_to": date_to, "page": page, "querystring": query.urlencode(),
    })
