"""Управленческий отчёт: брони, завершённые визиты и интервалы занятости.
Даты относятся к смене 04:00–04:00; старые фактические интервалы не реконструируются.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from statistics import median
from math import ceil

from django.db.models import Count, Min, Q, Prefetch
from django.utils import timezone

from .booking import business_date, booking_interval
from .venue import interval_from_hours, policy
from .models import AnalyticsTracking, ArchivedRequestTotal, ChangeLog, GuestRequest, HallOccupancy, HallTable, VenueException
from .occupancy import shift_cutoff

DAY = timedelta(days=1)
SERVICES = dict(GuestRequest.Service.choices)
STATUSES = dict(GuestRequest.Status.choices)
WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
HOURS = list(range(12, 26))


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    service: str = ""

    @property
    def days(self):
        return (self.end - self.start).days + 1

    @property
    def dates(self):
        return (self.start + i * DAY for i in range(self.days))

    @property
    def bounds(self):
        return shift_cutoff(self.start - DAY), shift_cutoff(self.end)


def parse_period(params, now=None):
    today = business_date(now)
    preset = params.get("preset", "30")
    days = int(preset) if preset in ("7", "30", "90") else 30
    start, end = today - (days - 1) * DAY, today
    if preset == "month":
        start = today.replace(day=1)
    if "date_from" in params or "date_to" in params:
        try:
            start = date.fromisoformat(params.get("date_from", ""))
            end = date.fromisoformat(params.get("date_to", ""))
        except (ValueError, TypeError):
            raise ValueError("Укажите обе корректные даты.")
    service = params.get("service", "")
    if service and service not in SERVICES:
        raise ValueError("Выберите услугу из списка.")
    if start < date(2000, 1, 1) or end < start or end > today or (end - start).days > 365:
        raise ValueError("Выберите период не более 366 дней: начало не позже конца, конец не позже текущей смены.")
    return Period(start, end, service)


def percent(n, d):
    return round(100 * n / d, 1) if d else None


def minutes(start, end):
    return max(0, (end - start).total_seconds() / 60)


def hours(value):
    return round(value / 60, 2)


def merge(intervals):
    result = []
    for start, end in sorted(intervals):
        if start >= end:
            continue
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def filtered(qs, period):
    return qs.filter(service=period.service) if period.service else qs


def report_visits(period):
    return filtered(GuestRequest.objects.filter(visit_date__range=(period.start, period.end)), period)


def completed_metrics(qs):
    return qs.filter(status="completed").aggregate(n=Count("pk"))["n"]


def build_report(period, now=None):
    now = now or timezone.now()
    begin, finish = period.bounds
    visits = report_visits(period)
    counts, statuses, services, staff, daily = Counter(), Counter(), defaultdict(Counter), {}, defaultdict(Counter)
    customers = set()
    for item in visits.select_related("assigned_to").only("visit_date", "service", "is_walkin", "status", "guests", "customer_id", "assigned_to__username", "assigned_to__first_name", "assigned_to__last_name").iterator(chunk_size=500):
        r = daily[item.visit_date]
        s = services[item.service]
        if not item.is_walkin:
            counts["bookings"] += 1
            r["bookings"] += 1
            s["bookings"] += 1
            statuses[item.status] += 1
            key = item.assigned_to_id
            label = (item.assigned_to.get_full_name() or item.assigned_to.username) if key else "Не назначен"
            row = staff.setdefault(key, {"name": label, "login": item.assigned_to.username if key else "", "bookings": 0, "completed": 0, "cancelled": 0, "actions": 0})
            row["bookings"] += 1
            row["completed"] += int(item.status == "completed")
            row["cancelled"] += int(item.status == "cancelled")
            if item.status == "cancelled":
                counts["cancelled"] += 1
                r["cancelled"] += 1
                s["cancelled"] += 1
        if item.status == "completed":
            counts["completed"] += 1
            counts["guests"] += item.guests
            r["completed"] += 1
            r["guests"] += item.guests
            s["completed"] += 1
            s["guests"] += item.guests
            if item.is_walkin:
                counts["walkins"] += 1
                r["walkins"] += 1
            elif item.customer_id:
                customers.add(item.customer_id)
                counts["linked_visits"] += 1
    counts["unique_customers"] = len(customers)
    counts["repeat_customers"] = (GuestRequest.objects.regular().filter(customer_id__in=customers,
        status="completed", visit_date__lte=period.end).order_by().values("customer_id")
        .annotate(n=Count("pk")).filter(n__gte=2).count()) if customers else 0
    incoming = filtered(GuestRequest.objects.regular().filter(created_at__gte=begin, created_at__lt=finish), period)
    counts.update(incoming.aggregate(incoming=Count("pk"), online=Count("pk", filter=Q(consent_at__isnull=False)),
                                     undated=Count("pk", filter=Q(visit_date__isnull=True))))
    # Первое зафиксированное действие сотрудника, не гарантия фактического контакта.
    times = incoming.filter(consent_at__isnull=False).annotate(first_action=Min("change_logs__created_at",
        filter=Q(change_logs__actor__isnull=False,
                            change_logs__created_at__lte=min(now, finish)))).values_list("created_at", "first_action")
    response = [minutes(created, action) for created, action in times if action and action >= created]
    counts["responded"] = len(response)
    logs = ChangeLog.objects.filter(actor__isnull=False, request__isnull=False, created_at__gte=begin, created_at__lt=finish)
    if period.service:
        logs = logs.filter(request__service=period.service)
    for actor in logs.order_by().values("actor_id", "actor__username", "actor__first_name", "actor__last_name").annotate(n=Count("pk")):
        name = " ".join(filter(None, (actor["actor__first_name"], actor["actor__last_name"]))) or actor["actor__username"]
        row = staff.setdefault(actor["actor_id"], {"name": name, "login": actor["actor__username"], "bookings": 0,
            "completed": 0, "cancelled": 0, "actions": 0})
        row["actions"] = actor["n"]
    previous = Period(period.start - period.days * DAY, period.start - DAY, period.service)
    old = completed_metrics(report_visits(previous))
    archive_overlap = filtered(ArchivedRequestTotal.objects.filter(month__range=(
        previous.start.replace(day=1), period.end.replace(day=1))), period).exists()
    occupancy = occupancy_report(period, visits, now)
    days = [{"date": d, **{k: daily[d][k] for k in ("bookings", "completed", "guests", "cancelled", "walkins")},
             "planned": hours(occupancy["planned_by_day"].get(d, 0)),
             "actual": hours(occupancy["actual_by_day"].get(d, 0)) if occupancy["tracking_day"] and d >= occupancy["tracking_day"] else None}
            for d in period.dates]
    groups = {}
    for d in days:
        day = d["date"]
        key = day if period.days <= 31 else (day - timedelta(days=day.weekday()) if period.days <= 90 else day.replace(day=1))
        row = groups.setdefault(key, {"label": day.strftime("%d.%m") if period.days <= 90 else day.strftime("%m.%Y"),
                                      "bookings": 0, "completed": 0, "walkins": 0})
        for k in ("bookings", "completed", "walkins"):
            row[k] += d[k]
    chart = list(groups.values())
    top = max([max(row["bookings"], row["completed"]) for row in chart] + [1])
    for row in chart:
        row["bookings_bar"] = round(row["bookings"] * 100 / top)
        row["completed_bar"] = round(row["completed"] * 100 / top)
    return {"period": period, "counts": {k: counts[k] for k in ("bookings", "completed", "guests", "walkins", "cancelled", "unique_customers", "repeat_customers", "linked_visits", "incoming", "online", "undated", "responded")}, "cancel_rate": percent(counts["cancelled"], counts["bookings"]),
        "repeat_rate": percent(counts["repeat_customers"], len(customers)),
        "previous": previous, "archive_overlap": archive_overlap, "previous_completed": old, "completed_delta": counts["completed"] - old,
        "response_median": round(median(response), 1) if response else None,
        "statuses": [{"name": label, "count": statuses[key], "bar": int(percent(statuses[key], counts["bookings"]) or 0)} for key, label in STATUSES.items()],
        "services": [{"name": label, **{k: services[key][k] for k in ("bookings", "completed", "guests", "cancelled")}} for key, label in SERVICES.items() if not period.service or key == period.service],
        "staff": sorted(staff.values(), key=lambda row: (not bool(row["login"]), row["name"].casefold(), row["login"])),
        "days": days, "chart": chart, "chart_group": "Дни" if period.days <= 31 else "Недели" if period.days <= 90 else "Месяцы",
        **occupancy}


def occupancy_report(period, visits, now):
    layout = {pk: (label, kind, active) for pk, label, kind, active in
              HallTable.objects.values_list("pk", "label", "kind", "is_active")}
    resources = {pk: label for pk, (label, kind, active) in layout.items() if active and kind in ("table", "zone")}
    capacity_day = Counter()
    available_by_table = Counter()
    plan, actual = defaultdict(list), defaultdict(list)
    plan_day, actual_day, plan_table, actual_table = (defaultdict(float) for _ in range(4))
    capacity_heat, used_heat = Counter(), Counter()
    quality = Counter()
    schedule = {}
    open_resources = {}
    weekly = policy().weekly
    exceptions = {e.day: e for e in VenueException.objects.filter(
        day__range=(period.start, period.end)).prefetch_related("closed_tables")}
    for day in period.dates:
        exception = exceptions.get(day)
        shift = interval_from_hours(day, exception.hours if exception else weekly[day.weekday()])
        if shift:
            schedule[day] = shift
            closed = {t.pk for t in exception.closed_tables.all()} if exception else set()
            opened = resources.keys() - closed
            open_resources[day] = opened
            duration = minutes(*shift)
            capacity_day[day] = len(opened) * duration
            for pk in opened:
                available_by_table[pk] += duration
    # The report follows custom opening hours, including early and overnight shifts.
    heat_hours = HOURS
    if schedule:
        heat_hours = list(range(
            min(shift[0].hour for shift in schedule.values()),
            max(ceil((shift[1] - datetime.combine(day, time.min)).total_seconds() / 3600)
                for day, shift in schedule.items()),
        ))
    for day, shift in schedule.items():
        for h in heat_hours:
            a = datetime.combine(day, time(0)) + timedelta(hours=h)
            capacity_heat[day.weekday(), h] += len(open_resources[day]) * minutes(max(a, shift[0]), min(a + timedelta(hours=1), shift[1]))
    for item in visits.exclude(status="cancelled").only("table_id", "visit_date", "visit_time", "duration_minutes").prefetch_related(Prefetch("extra_tables", queryset=HallTable.objects.only("pk"))).iterator(chunk_size=500):
        ids = {item.table_id, *(t.pk for t in item.extra_tables.all())} & resources.keys()
        if not ids:
            quality["unassigned"] += 1
            continue
        if not item.visit_time:
            quality["missing_time"] += 1
            continue
        shift = schedule.get(item.visit_date)
        if not shift:
            quality["outside"] += 1
            continue
        if ids - open_resources[item.visit_date]:
            quality["closed_resource"] += 1
        ids &= open_resources[item.visit_date]
        if not ids:
            continue
        if not item.duration_minutes:
            quality["default_duration"] += 1
        a, b = booking_interval(item)
        a, b = max(a, shift[0]), min(b, shift[1])
        if b <= a:
            quality["outside"] += 1
            continue
        for pk in ids:
            plan[item.visit_date, pk].append((a, b))
    for (day, pk), intervals in plan.items():
        for a, b in merge(intervals):
            duration = minutes(a, b)
            plan_day[day] += duration
            plan_table[pk] += duration
            for h in heat_hours:
                start = datetime.combine(day, time(0)) + timedelta(hours=h)
                used_heat[day.weekday(), h] += minutes(max(a, start), min(b, start + timedelta(hours=1)))
    tracking = AnalyticsTracking.objects.filter(pk=1).first()
    tracking_start = tracking.started_at if tracking else None
    tracking_day = business_date(tracking_start) if tracking_start else None
    actual_available = bool(tracking_start and tracking_start < period.bounds[1] and tracking_start <= now)
    labels = dict(resources)
    open_count = 0
    if actual_available:
        for row in filtered(HallOccupancy.objects.filter(business_day__range=(period.start, period.end)), period).only(
                "business_day", "started_at", "ended_at", "table", "table_label").iterator(chunk_size=500):
            a = max(row.started_at, tracking_start, shift_cutoff(row.business_day - DAY))
            b = min(row.ended_at or now, now, shift_cutoff(row.business_day))
            if b <= a:
                continue
            key = row.table_id or ("deleted", row.table_label)
            labels.setdefault(key, row.table_label)
            actual[row.business_day, key].append((a, b))
            open_count += int(row.ended_at is None)
        for (day, pk), intervals in actual.items():
            n = sum(minutes(a, b) for a, b in merge(intervals))
            actual_day[day] += n
            actual_table[pk] += n
    heatmap = []
    for wd, name in enumerate(WEEKDAYS):
        cells = []
        for h in heat_hours:
            pct = percent(used_heat[wd, h], capacity_heat[wd, h])
            cells.append({"value": pct, "level": min(4, ceil(pct / 25)) if pct else 0})
        heatmap.append({"name": name, "cells": cells})
    group_totals = defaultdict(Counter)
    tables = [{"name": label, "active": pk in resources,
        "kind": layout[pk][1] if pk in layout and layout[pk][1] in ("table", "zone") else "unknown",
        "capacity": hours(available_by_table[pk]) if pk in resources else None,
        "planned": hours(plan_table[pk]) if pk in resources else None,
        "rate": percent(plan_table[pk], available_by_table[pk]) if pk in resources else None,
        "actual": hours(actual_table[pk]) if actual_available else None}
        for pk, label in labels.items()]
    for pk in labels:
        kind = layout[pk][1] if pk in layout and layout[pk][1] in ("table", "zone") else "unknown"
        group = group_totals[kind]
        group["capacity"] += available_by_table[pk]
        group["planned"] += plan_table[pk]
        group["actual"] += actual_table[pk]
        group["resources"] += int(pk in resources)
    resource_groups = [{"name": name, "resources": group_totals[kind]["resources"],
        "capacity": hours(group_totals[kind]["capacity"]), "planned": hours(group_totals[kind]["planned"]),
        "rate": percent(group_totals[kind]["planned"], group_totals[kind]["capacity"]),
        "actual": hours(group_totals[kind]["actual"]) if actual_available else None}
        for kind,name in (("table","Столы"),("zone","Зоны"),("unknown","Неизвестный / прежний тип"))
        if kind in group_totals]
    return {"planned_by_day": dict(plan_day), "actual_by_day": dict(actual_day), "capacity_by_day": dict(capacity_day),
        "resource_groups": resource_groups,
        "planned_hours": hours(sum(plan_day.values())), "planned_rate": percent(sum(plan_day.values()), sum(available_by_table.values())),
        "capacity_hours": hours(sum(available_by_table.values())), "resource_count": len(resources),
        "actual_hours": hours(sum(actual_day.values())) if actual_available else None,
        "tracking_start": tracking_start, "tracking_day": tracking_day, "actual_partial": not actual_available or tracking_start > period.bounds[0],
        "open_count": open_count, "tables": tables, "heatmap": heatmap,
        "heat_hours": [f"{h % 24:02d}" for h in heat_hours], "quality": {k: quality[k] for k in ("unassigned", "missing_time", "default_duration", "outside", "closed_resource")}}
