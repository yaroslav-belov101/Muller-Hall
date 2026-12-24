"""Plan changes, personal schedules and factual time reports; no payroll inference."""
from datetime import date, datetime, time, timedelta, timezone as utc_timezone

from django.contrib.auth import get_user_model
from django.db.models import F, Q
from django.utils import timezone
from django.utils.dateparse import parse_date

from .models import PlannedShift, StaffShift
from .roles import ADMIN, BARTENDER, CHIEF, ROLES, WAITER, staff_role
from .staff_notices import notify_employee

User = get_user_model()
MAX_RANGE = 31
MAX_HORIZON = 365


def position_of(employee):
    """Historical/disabled accounts retain their displayed group, not access."""
    if employee.is_superuser:
        return CHIEF
    roles = [g.name for g in employee.groups.all() if g.name in ROLES]
    return roles[0] if len(roles) == 1 else None


def can_plan(actor, employee):
    role = staff_role(actor)
    if not employee.is_active or not employee.is_staff or not position_of(employee):
        return False
    if employee.is_superuser and not actor.is_superuser:
        return False
    if role == CHIEF:
        return True
    return role == ADMIN and (actor.pk == employee.pk or position_of(employee) in (WAITER, BARTENDER))


def may_cancel_plan(actor, employee):
    role = staff_role(actor)
    if employee.is_superuser and not actor.is_superuser:
        return False
    return role == CHIEF or (role == ADMIN and
        (actor.pk == employee.pk or position_of(employee) in (WAITER, BARTENDER)))


def scoped_employees(actor):
    """Only managers see a team. Admin cannot inspect other managers' new reports."""
    role = staff_role(actor)
    if role not in (CHIEF, ADMIN):
        return [actor]
    users = User.objects.filter(is_staff=True).only("pk", "username", "first_name", "last_name", "is_staff", "is_active", "is_superuser").prefetch_related("groups").order_by("username")
    return [u for u in users if role == CHIEF or u.pk == actor.pk or
            (not u.is_superuser and position_of(u) in (WAITER, BARTENDER))]


def local_boundary(day):
    return timezone.make_aware(datetime.combine(day, time.min), timezone.get_current_timezone()).astimezone(utc_timezone.utc)


def safe_day(raw, fallback=None):
    if not raw:
        return fallback
    try:
        value = parse_date(raw)
    except (ValueError, TypeError):
        return None
    return value if value and 1900 <= value.year <= 9998 else None


def monday(day):
    return day - timedelta(days=day.weekday())


def duration_text(seconds):
    minutes = max(0, int(seconds // 60))
    hours, minutes = divmod(minutes, 60)
    return f"{hours} ч {minutes:02d} мин"


def clipped(intervals, start, end):
    """Union clipped UTC intervals, robust to overlap, malformed rows and midnight."""
    start, end = start.astimezone(utc_timezone.utc), end.astimezone(utc_timezone.utc)
    rows = []
    for left, right in intervals:
        if left is None or right is None:
            continue
        left = max(start, left.astimezone(utc_timezone.utc))
        right = min(end, right.astimezone(utc_timezone.utc))
        if left < right:
            rows.append((left, right))
    merged = []
    for left, right in sorted(rows):
        if merged and left <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(right, merged[-1][1]))
        else:
            merged.append((left, right))
    return merged


def seconds_of(rows):
    return sum((b - a).total_seconds() for a, b in rows)


def time_report(employees, start, end, now):
    """Inclusive displayed dates become half-open UTC period; separate unfinished time."""
    lower, upper = local_boundary(start), local_boundary(end + timedelta(days=1))
    ids = [u.pk for u in employees]
    actual = StaffShift.objects.filter(employee_id__in=ids, started_at__lt=upper).filter(
        Q(ended_at__gt=lower) | Q(ended_at__isnull=True)).values_list("employee_id", "started_at", "ended_at")
    planned = PlannedShift.objects.filter(employee_id__in=ids, cancelled_at__isnull=True,
        starts_at__lt=upper, ends_at__gt=lower).values_list("employee_id", "starts_at", "ends_at")
    by_user = {u.pk: {"closed": [], "open": [], "planned": []} for u in employees}
    for employee_id, left, right in actual:
        if right is None:
            by_user[employee_id]["open"].append((left, now))
        else:
            by_user[employee_id]["closed"].append((left, min(right, now)))
    for employee_id, left, right in planned:
        by_user[employee_id]["planned"].append((left, right))
    rows = []
    totals = {"planned_seconds": 0, "closed_seconds": 0, "open_seconds": 0}
    for employee in employees:
        bucket = by_user[employee.pk]
        completed = clipped(bucket["closed"], lower, upper)
        opened = clipped(bucket["open"], lower, upper)
        # Any overlap with an already confirmed interval must not be added twice.
        closed_seconds = seconds_of(completed)
        open_seconds = max(0, seconds_of(clipped(completed + opened, lower, upper)) - closed_seconds)
        planned_seconds = seconds_of(clipped(bucket["planned"], lower, upper))
        if not (planned_seconds or closed_seconds or open_seconds or employee.is_active):
            continue
        row = {"employee": employee, "position": position_of(employee) or "Без должности",
            "planned_seconds": planned_seconds, "closed_seconds": closed_seconds, "open_seconds": open_seconds,
            "planned": duration_text(planned_seconds), "closed": duration_text(closed_seconds), "open": duration_text(open_seconds),
            "has_open": bool(opened)}
        for key in totals:
            totals[key] += row[key]
        rows.append(row)
    totals.update({key.removesuffix("_seconds"): duration_text(value) for key, value in list(totals.items())})
    return rows, totals


def personal_plan(employee, now):
    return PlannedShift.objects.filter(employee=employee, cancelled_at__isnull=True,
        ends_at__gt=now).order_by("starts_at", "pk").first()


def cancel_future_plans(employee, now=None):
    """Call inside the same write gate as a role/deactivation change."""
    now = now or timezone.now()
    count = PlannedShift.objects.filter(employee=employee, cancelled_at__isnull=True,
        starts_at__gte=now).update(cancelled_at=now, updated_at=now, revision=F("revision") + 1)
    if count:
        notify_employee(employee.pk, f"Будущие плановые смены отменены из-за изменения доступа или должности ({count}).")
    return count
