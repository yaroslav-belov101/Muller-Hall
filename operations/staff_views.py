"""Безопасное управление должностями без предоставления обычному сотруднику Django Admin."""
import hashlib
import json

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.models import Group
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import PermissionDenied
from .db_transactions import operational_write
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from django.utils import timezone
from .models import ChangeLog, PlannedShift, StaffShift
from .roles import CHIEF, ROLES, staff_role
from .shifts import close_employee_shifts
from .staff_planning import cancel_future_plans, position_of
from .request_common import log_change, staff_perm_required

MANAGE = "operations.manage_staff"
User = get_user_model()


def version(user):
    bits = [user.username, user.first_name, user.last_name, user.is_active, user.password,
            list(user.groups.order_by("pk").values_list("pk", flat=True))]
    return hashlib.sha256(json.dumps(bits, ensure_ascii=False).encode()).hexdigest()


class EmployeeForm(forms.Form):
    username = forms.CharField(label="Логин", max_length=150, validators=[UnicodeUsernameValidator()])
    first_name = forms.CharField(label="Имя", max_length=150, required=False)
    last_name = forms.CharField(label="Фамилия", max_length=150, required=False)
    role = forms.ChoiceField(label="Должность")
    active = forms.BooleanField(label="Аккаунт активен", required=False, initial=True)
    password1 = forms.CharField(label="Новый пароль", widget=forms.PasswordInput, required=False, max_length=128)
    password2 = forms.CharField(label="Повторите пароль", widget=forms.PasswordInput, required=False, max_length=128)
    version = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(self, *args, actor, employee=None, **kwargs):
        self.employee = employee
        super().__init__(*args, **kwargs)
        self.fields["role"].choices = [(r, r) for r in ROLES if actor.is_superuser or r != CHIEF]
        if employee:
            self.initial.update(username=employee.username, first_name=employee.first_name,
                last_name=employee.last_name, role=staff_role(employee), active=employee.is_active,
                version=version(employee))
            self.fields["username"].disabled = True
            # A disabled account still has a position, despite staff_role returning None.
            current = list(employee.groups.filter(name__in=ROLES).values_list("name", flat=True))
            if len(current) == 1:
                self.initial["role"] = current[0]
        else:
            self.fields["password1"].required = self.fields["password2"].required = True

    def clean_username(self):
        username = self.cleaned_data["username"]
        if not self.employee and User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError("Этот логин уже используется.")
        return username

    def clean(self):
        data = super().clean()
        first, second = data.get("password1"), data.get("password2")
        if first != second:
            self.add_error("password2", "Пароли не совпадают.")
        elif first:
            user = self.employee or User(username=data.get("username", ""),
                first_name=data.get("first_name", ""), last_name=data.get("last_name", ""))
            try:
                password_validation.validate_password(first, user)
            except forms.ValidationError as e:
                self.add_error("password1", e)
        return data


def editable(actor, employee):
    if employee.is_superuser or actor.pk == employee.pk:
        return False
    return actor.is_superuser or all(group.name != CHIEF for group in employee.groups.all())


@never_cache
@staff_perm_required(MANAGE)
@require_GET
def employees(request):
    rows = list(User.objects.filter(is_staff=True).only("pk", "username", "first_name", "last_name", "is_active", "is_superuser").prefetch_related("groups").order_by("-is_active", "username"))
    now = timezone.now()
    open_shifts = set(StaffShift.objects.filter(ended_at__isnull=True).values_list("employee_id", flat=True))
    next_plans = {}
    for plan in PlannedShift.objects.filter(cancelled_at__isnull=True, ends_at__gt=now).order_by("starts_at", "pk"):
        next_plans.setdefault(plan.employee_id, plan)
    q = request.GET.get("q", "").strip()[:150]
    role = request.GET.get("role", "")
    if role not in ROLES:
        role = ""
    state = request.GET.get("state", "")
    if state not in ("active", "disabled", "on_shift"):
        state = ""
    counts = {"total": len(rows), "active": sum(row.is_active for row in rows), "on_shift": sum(row.pk in open_shifts for row in rows)}
    visible = []
    for row in rows:
        position = position_of(row)
        row.position = "Главный администратор (система)" if row.is_superuser else position or "Должность не назначена"
        row.editable = editable(request.user, row)
        row.on_shift = row.pk in open_shifts
        row.next_plan = next_plans.get(row.pk)
        if q and q.casefold() not in f"{row.username} {row.get_full_name()}".casefold():
            continue
        if role and position != role:
            continue
        if (state == "active" and not row.is_active) or (state == "disabled" and row.is_active) or (state == "on_shift" and not row.on_shift):
            continue
        visible.append(row)
    return render(request, "operations/employees.html", {"employees": visible, "q": q, "role_filter": role,
                  "state_filter": state, "roles": ROLES, "counts": counts})



@never_cache
@staff_perm_required(MANAGE)
@require_http_methods(["GET", "POST"])
def employee_edit(request, pk=None):
    if request.method == "POST":
        with operational_write():
            actor = get_object_or_404(User.objects.select_for_update(), pk=request.user.pk)
            if not actor.has_perm(MANAGE) or not actor.is_staff or not actor.is_active:
                raise PermissionDenied
            employee = get_object_or_404(User.objects.select_for_update(), pk=pk, is_staff=True) if pk else None
            if employee and not editable(actor, employee):
                raise PermissionDenied("Нельзя менять эту учётную запись.")
            if employee and request.POST.get("version") != version(employee):
                messages.error(request, "Учётная запись уже изменена. Повторите правку.")
                return redirect("employee_edit", pk=pk)
            form = EmployeeForm(request.POST, actor=actor, employee=employee)
            if form.is_valid():
                data = form.cleaned_data
                target = employee or User(username=data["username"], is_staff=True)
                target.first_name, target.last_name, target.is_active = data["first_name"], data["last_name"], data["active"]
                if data["password1"]:
                    target.set_password(data["password1"])
                target.save()
                previous = list(target.groups.filter(name__in=ROLES).values_list("name", flat=True))
                target.groups.remove(*Group.objects.filter(name__in=ROLES))
                target.groups.add(Group.objects.get(name=data["role"]))
                if employee and (not target.is_active or previous != [data["role"]]):
                    cancelled = cancel_future_plans(target)
                    if cancelled:
                        log_change(request, None, ChangeLog.Action.UPDATED, f"Сотрудник №{target.pk}: отменено будущих плановых смен: {cancelled}")
                    if close_employee_shifts(target):
                        log_change(request, None, ChangeLog.Action.UPDATED,
                                   f"Сотрудник №{target.pk}: смена закрыта при изменении доступа")
                log_change(request, None, ChangeLog.Action.UPDATED, f"Сотрудник №{target.pk}: изменена учётная запись", {
                    "Должность": {"было": ", ".join(previous) or "—", "стало": data["role"]},
                    "Активен": {"было": "—", "стало": "Да" if target.is_active else "Нет"},
                })
                messages.success(request, "Учётная запись сохранена.")
                return redirect("employees")
    else:
        employee = get_object_or_404(User, pk=pk, is_staff=True) if pk else None
        if employee and not editable(request.user, employee):
            raise PermissionDenied("Нельзя менять эту учётную запись.")
        form = EmployeeForm(actor=request.user, employee=employee)
    return render(request, "operations/employee_edit.html", {"form": form, "employee": employee})
