"""Общий снимок схемы для HTML и защищённого фонового обновления."""
import hashlib
import json
from datetime import datetime, time, timedelta

from django.db.models import F, Prefetch
from django.urls import reverse
from django.utils.dateparse import parse_date

from .booking import CLOSED, booking_interval, business_date
from .hall_layout import DRAWING
from .models import DURATION_CHOICES, GuestRequest, HallOccupancy, HallTable
from .shifts import assigned_resource_ids
from .service_orders import can_manage, is_manager, VIEW_PERMISSION
from .models import ServiceOrder


def selected_day(request, today):
    try:
        day = parse_date(request.GET.get("date", "")) or today
    except ValueError:
        day = today
    return today if day.year < 2 or day.year >= 9999 else day


def booking_entry(item, day, private=True):
    interval = booking_interval(item)
    base = datetime.combine(day, time.min)
    offset = (item.visit_date - day).days * 1440
    return {
        "id": item.pk, "version": item.updated_at.isoformat(), "name": item.name if private else ("Гости без брони" if item.is_walkin else f"Бронь №{item.pk}"), "phone": item.phone if private else "", "guests": item.guests,
        "time": f"{item.visit_time:%H:%M}" if item.visit_time else "",
        "visit_date": item.visit_date.isoformat(), "day_offset": offset,
        "start": (interval[0] - base).total_seconds() / 60 if interval else None,
        "end": (interval[1] - base).total_seconds() / 60 if interval else None,
        "status": item.status, "status_label": item.get_status_display(),
        "service": item.get_service_display(), "duration": item.duration_minutes, "duration_label": item.duration_label,
        "walkin": item.is_walkin, "state": item.shift_state,
        "event_type": item.event_type if private else "", "comment": item.comment if private else "", "staff_note": item.staff_note if private else "",
        "assigned_to": (item.assigned_to.get_full_name() or item.assigned_to.get_username()) if private and item.assigned_to_id else "",
        "table_id": item.table_id, "tables": [t.pk for t in item.extra_tables.all()],
        "url": reverse("request_detail", args=[item.pk]) if private else "",
        "assign_url": reverse("set_request_table", args=[item.pk]) if private else "",
    }


def hall_version(tables):
    fields = ("pk", "label", "kind", "shape", "x", "y", "w", "h", "seats", "note", "is_active", "online_service")
    payload = [[getattr(t, field) for field in fields] for t in tables]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()


def hall_snapshot_data(request, day, now):
    today = business_date(now)
    can_edit = request.user.has_perm("operations.change_halltable")
    can_assign = request.user.has_perm("operations.change_guestrequest")
    can_serve = request.user.has_perm("operations.serve_hall")
    private = request.user.has_perm("operations.view_guestrequest")
    tables = list(HallTable.objects.all() if can_edit else HallTable.objects.filter(is_active=True))
    layout_version = hall_version(tables) if can_edit else None
    tables = [t for t in tables if t.label not in {'61', '62', '63', '64', '65'} or t.is_active]
    visible_ids = {t.pk for t in tables}
    day_requests = (GuestRequest.objects.filter(visit_date__range=(day - timedelta(days=1), day + timedelta(days=1)))
                    .exclude(status=GuestRequest.Status.CANCELLED)
                    .order_by("visit_date", F("visit_time").asc(nulls_last=True), "pk")
                    .prefetch_related(Prefetch("extra_tables", queryset=HallTable.objects.only("pk"))))
    if private:
        day_requests = day_requests.select_related("assigned_to")
    else:
        # Do not retrieve contacts, notes or employee names for a waiter snapshot.
        day_requests = day_requests.only("pk", "updated_at", "guests", "visit_time", "visit_date",
            "status", "service", "duration_minutes", "is_walkin", "shift_state", "table")
    # One query for actual occupancy, never reconstruct a start from a scheduled booking.
    started = {}
    if day == today:
        started = {(request_id, table_id): start.isoformat() for request_id, table_id, start in
                   HallOccupancy.objects.filter(business_day=today, ended_at__isnull=True,
                       started_at__lte=now, table_id__in=visible_ids)
                   .values_list("request_id", "table_id", "started_at")}
    bookings, adjacent, unassigned = {}, {}, []
    active_ids = {t.pk for t in tables if t.is_active and t.is_bookable}
    personal_ids = assigned_resource_ids(request.user) if can_serve and not can_assign else set()
    order_access = can_manage(request.user) and request.user.has_perm(VIEW_PERMISSION)
    order_managers = is_manager(request.user)
    open_order_visits = set(ServiceOrder.objects.filter(state="open", visit__visit_date__range=(day-timedelta(days=1),day+timedelta(days=1))).values_list("visit_id",flat=True))
    for item in day_requests:
        if item.visit_date != day:
            if not item.table_id or item.status in CLOSED:
                continue
            entry = booking_entry(item, day, private)
            # Интервал до 04:00 плюс максимальная продолжительность заявки (8 часов).
            # Соседние смены нужны только если могут пересечь выбранный интервал.
            start, end = entry["start"], entry["end"]
            if start is not None and (end <= 240 or start >= 2160):
                continue
            if start is None and entry["day_offset"] < 0:
                continue
            for table_id in {item.table_id, *entry["tables"]} & visible_ids:
                adjacent.setdefault(table_id, []).append(entry)
        elif item.table_id:
            entry = booking_entry(item, day, private)
            resources = {item.table_id, *entry["tables"]}
            assigned_visible = resources & visible_ids
            if (order_access and day == today and item.status in ("confirmed","in_progress")
                    and item.shift_state in ("seated","bill") and 1 <= item.guests <= 300
                    and resources.issubset(active_ids) and (order_managers or resources.issubset(personal_ids))):
                entry["order_url"] = reverse("visit_order",args=[item.pk])
            if item.pk in open_order_visits and (order_managers or resources.issubset(personal_ids)):
                entry["order_open"] = True
            for table_id in assigned_visible:
                bookings.setdefault(table_id, []).append({
                    **entry, "serviceStartedAt": started.get((item.pk, table_id))
                    if item.shift_state in ("seated", "bill") and item.status not in CLOSED else None,
                })
            if private and not assigned_visible and item.status not in CLOSED:
                unassigned.append(entry)
        elif private and item.service in (GuestRequest.Service.TABLE, GuestRequest.Service.BANQUET) and item.status not in CLOSED:
            unassigned.append(booking_entry(item, day, private))
    return {
        "newUrl": reverse("request_new"), "snapshotUrl": reverse("hall_snapshot"),
        "layoutVersion": layout_version,
        "tables": [
            {"id": t.pk, "label": t.label, "kind": t.kind, "shape": t.shape, "x": t.x, "y": t.y, "w": t.w,
             "h": t.h, "seats": t.seats, "online_service": t.online_service, "note": t.note if private else "", "is_active": t.is_active, "bookable": t.is_bookable}
            for t in tables
        ],
        "bookings": bookings, "adjacent": adjacent, "unassigned": unassigned,
        "canEdit": can_edit, "canAssign": can_assign, "canServe": can_serve,
        "myTableIds": sorted(personal_ids),
        "drawing": DRAWING if can_edit else {},
        "saveUrl": reverse("hall_save"), "seatUrl": reverse("hall_seat"),
        "isToday": day == today, "businessDate": today.isoformat(), "now": f"{now:%H:%M}", "serverNow": now.isoformat(), "date": day.isoformat(),
        "onlineServices": [("", "Не участвует")] + list(HallTable.OnlineService.choices),
        "kinds": list(HallTable.Kind.choices), "shapes": list(HallTable.Shape.choices),
        "plan": {"w": HallTable.PLAN_WIDTH, "h": HallTable.PLAN_HEIGHT},
        "defaultDuration": GuestRequest.DEFAULT_DURATION, "durations": DURATION_CHOICES,
    }
