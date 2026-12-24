"""Staff schedule UI. Mutations serialized with other operational writes."""
from datetime import datetime, time, timedelta
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from .db_transactions import operational_write
from .models import ChangeLog, PlannedShift
from .request_common import log_change, safe_pk
from .roles import ADMIN, CHIEF, staff_role
from .staff_notices import notify_employee
from .staff_planning import (MAX_HORIZON, MAX_RANGE, can_plan, duration_text, local_boundary,
                           monday, position_of, safe_day, scoped_employees, time_report, may_cancel_plan)

User = get_user_model()


def require_staff(user):
    role = staff_role(user)
    if not role:
        raise PermissionDenied
    return role


def require_manager(user):
    if require_staff(user) not in (ADMIN, CHIEF):
        raise PermissionDenied


def schedule_url(day):
    return reverse("staff_schedule") + "?" + urlencode({"week": monday(day).isoformat()})


def plan_message(plan):
    start, end = timezone.localtime(plan.starts_at), timezone.localtime(plan.ends_at)
    return f"{start:%d.%m.%Y %H:%M} — {end:%d.%m.%Y %H:%M}"


class PlanForm(forms.Form):
    employee = forms.ModelChoiceField(queryset=User.objects.none(), label="Сотрудник")
    starts_at = forms.DateTimeField(label="Начало", widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}))
    ends_at = forms.DateTimeField(label="Окончание", widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}))
    revision = forms.IntegerField(required=False, min_value=1, widget=forms.HiddenInput())

    def __init__(self, *args, actor, plan=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.plan = plan
        self.fields["employee"].queryset = User.objects.filter(pk__in=[
            u.pk for u in scoped_employees(actor) if can_plan(actor, u)]).order_by("username")
        self.fields["employee"].label_from_instance = lambda u: u.get_full_name() or u.username
        if plan:
            self.initial.update(employee=plan.employee_id, starts_at=plan.starts_at,
                                ends_at=plan.ends_at, revision=plan.revision)
            self.fields["employee"].disabled = True
            self.fields["revision"].required = True

    def clean(self):
        data = super().clean()
        start, end = data.get("starts_at"), data.get("ends_at")
        now = timezone.now()
        if start and (start < now or start > now + timedelta(days=MAX_HORIZON)):
            self.add_error("starts_at", "Начало должно быть в будущем, не более чем на 365 дней вперёд.")
        if start and end:
            delta = end - start
            if not timedelta(minutes=30) <= delta <= timedelta(hours=24):
                self.add_error("ends_at", "Продолжительность — от 30 минут до 24 часов.")
        return data


@login_required
@never_cache
@require_GET
def staff_schedule(request):
    role = require_staff(request.user)
    today = timezone.localdate()
    selected = safe_day(request.GET.get("week"), today)
    if selected is None:
        return render(request, "operations/staff_schedule.html", {"error": "Проверьте выбранную дату."}, status=400)
    week = monday(selected)
    end = week + timedelta(days=7)
    lower, upper = local_boundary(week), local_boundary(end)
    employees = scoped_employees(request.user)
    ids = {e.pk for e in employees}
    selected_id = safe_pk(request.GET.get("employee"))
    if selected_id and selected_id not in ids:
        raise PermissionDenied
    show_cancelled = request.GET.get("cancelled") == "1"
    plans = PlannedShift.objects.filter(employee_id__in=ids, starts_at__lt=upper,
        ends_at__gt=lower).select_related("employee").only("pk", "employee_id", "employee__username",
            "employee__first_name", "employee__last_name", "position", "starts_at", "ends_at", "cancelled_at", "revision")
    if selected_id:
        plans = plans.filter(employee_id=selected_id)
    if not show_cancelled:
        plans = plans.filter(cancelled_at__isnull=True)
    people = {e.pk: e for e in employees}
    now = timezone.now()
    days = [{"day": week + timedelta(days=i), "plans": []} for i in range(7)]
    for plan in plans:
        start_date = timezone.localdate(plan.starts_at)
        # Shifts crossing week start remain visible on Monday, with full dates.
        slot = max(0, (start_date - week).days)
        employee = people[plan.employee_id]
        plan.needs_review = not employee.is_active or position_of(employee) != plan.position
        plan.can_cancel = not plan.cancelled_at and plan.starts_at > now and may_cancel_plan(request.user, employee)
        plan.can_edit = plan.can_cancel and not plan.needs_review and can_plan(request.user, employee)
        plan.duration = duration_text((plan.ends_at - plan.starts_at).total_seconds())
        days[slot]["plans"].append(plan)
    return render(request, "operations/staff_schedule.html", {
        "manager": role in (ADMIN, CHIEF), "employees": employees, "selected_id": selected_id,
        "show_cancelled": show_cancelled, "days": days, "week": week, "last_day": end-timedelta(days=1),
        "previous": week-timedelta(days=7), "next": end, "today": today, "has_candidates": any(can_plan(request.user, e) for e in employees),
    })


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def staff_plan_edit(request, pk=None):
    require_manager(request.user)
    if request.method == "POST":
        with operational_write():
            actor = get_object_or_404(User.objects.select_for_update(), pk=request.user.pk)
            require_manager(actor)
            plan = get_object_or_404(PlannedShift.objects.select_for_update(), pk=pk) if pk else None
            if plan and (not can_plan(actor, plan.employee) or position_of(plan.employee) != plan.position):
                raise PermissionDenied
            if plan and (plan.cancelled_at or plan.starts_at <= timezone.now()):
                messages.error(request, "Начавшуюся или отменённую смену нельзя изменить.")
                return redirect(schedule_url(timezone.localdate(plan.starts_at)))
            form = PlanForm(request.POST, actor=actor, plan=plan)
            if form.is_valid():
                data = form.cleaned_data
                employee = get_object_or_404(User.objects.select_for_update(), pk=data["employee"].pk)
                if not can_plan(actor, employee):
                    raise PermissionDenied
                start, end = data["starts_at"], data["ends_at"]
                if plan and data["revision"] != plan.revision:
                    form.add_error(None, "График уже изменён. Откройте смену заново.")
                    return render(request, "operations/staff_plan_form.html", {"form": form, "plan": plan}, status=409)
                conflicts = PlannedShift.objects.filter(employee=employee, cancelled_at__isnull=True,
                    starts_at__lt=end, ends_at__gt=start)
                if plan:
                    conflicts = conflicts.exclude(pk=plan.pk)
                if conflicts.exists():
                    form.add_error(None, "Интервал пересекается с другой плановой сменой сотрудника.")
                    return render(request, "operations/staff_plan_form.html", {"form": form, "plan": plan}, status=409)
                if plan and (plan.starts_at, plan.ends_at) == (start, end):
                    return redirect(schedule_url(timezone.localdate(start)))
                if plan:
                    plan.starts_at, plan.ends_at = start, end
                    plan.revision += 1
                    plan.save(update_fields=["starts_at", "ends_at", "revision", "updated_at"])
                    action = "Изменена"
                else:
                    plan = PlannedShift.objects.create(employee=employee, position=position_of(employee),
                        starts_at=start, ends_at=end, created_by=actor)
                    action = "Назначена"
                log_change(request, None, ChangeLog.Action.UPDATED, f"{action} плановая смена №{plan.pk} сотрудника №{employee.pk}: {plan_message(plan)}")
                notify_employee(employee.pk, f"{action} плановая смена: {plan_message(plan)}.")
                messages.success(request, "График сохранён.")
                return redirect(schedule_url(timezone.localdate(start)))
    else:
        plan = get_object_or_404(PlannedShift, pk=pk) if pk else None
        if plan and (not can_plan(request.user, plan.employee) or position_of(plan.employee) != plan.position):
            raise PermissionDenied
        if plan and (plan.cancelled_at or plan.starts_at <= timezone.now()):
            messages.error(request, "Начавшуюся или отменённую смену нельзя изменить.")
            return redirect(schedule_url(timezone.localdate(plan.starts_at)))
        chosen = safe_day(request.GET.get("day"), timezone.localdate() + timedelta(days=1))
        if not chosen:
            chosen = timezone.localdate()+timedelta(days=1)
        default_start = datetime.combine(chosen, time(12))
        current = timezone.localtime().replace(tzinfo=None)
        if default_start < current:
            default_start = (current + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        initial = {"starts_at": default_start, "ends_at": default_start+timedelta(hours=8)}
        form = PlanForm(actor=request.user, plan=plan, initial=initial)
    return render(request, "operations/staff_plan_form.html", {"form": form, "plan": plan})


@login_required
@never_cache
@require_POST
def staff_plan_cancel(request, pk):
    require_manager(request.user)
    with operational_write():
        actor = get_object_or_404(User.objects.select_for_update(), pk=request.user.pk)
        require_manager(actor)
        plan = get_object_or_404(PlannedShift.objects.select_for_update(), pk=pk)
        if not may_cancel_plan(actor, plan.employee):
            raise PermissionDenied
        target = schedule_url(timezone.localdate(plan.starts_at))
        if plan.cancelled_at:
            return redirect(target)
        if safe_pk(request.POST.get("revision")) != plan.revision or plan.starts_at <= timezone.now():
            messages.error(request, "Смена уже изменена или началась. Обновите график.")
            return redirect(target)
        plan.cancelled_at = timezone.now()
        plan.revision += 1
        plan.save(update_fields=["cancelled_at", "revision", "updated_at"])
        log_change(request, None, ChangeLog.Action.UPDATED, f"Отменена плановая смена №{plan.pk} сотрудника №{plan.employee_id}")
        notify_employee(plan.employee_id, f"Отменена плановая смена: {plan_message(plan)}.")
        messages.success(request, "Плановая смена отменена. Фактические смены не изменены.")
        return redirect(target)


@login_required
@never_cache
@require_GET
def staff_time_report(request):
    role = require_staff(request.user)
    today = timezone.localdate()
    start = safe_day(request.GET.get("date_from"), today.replace(day=1))
    end = safe_day(request.GET.get("date_to"), today)
    employees = scoped_employees(request.user)
    selected = safe_pk(request.GET.get("employee"))
    if selected and selected not in {e.pk for e in employees}:
        raise PermissionDenied
    context = {"manager": role in (ADMIN, CHIEF), "employees": employees, "selected_id": selected,
               "date_from": request.GET.get("date_from", today.replace(day=1).isoformat()),
               "date_to": request.GET.get("date_to", today.isoformat())}
    if not start or not end or start > end or (end-start).days >= MAX_RANGE:
        return render(request, "operations/staff_time_report.html", {**context, "error": "Выберите период не более 31 календарного дня."}, status=400)
    if selected:
        employees = [e for e in employees if e.pk == selected]
    rows, totals = time_report(employees, start, end, timezone.now())
    return render(request, "operations/staff_time_report.html", {**context, "rows": rows, "totals": totals})
