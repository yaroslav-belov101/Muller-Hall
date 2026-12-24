"""Role-specific workspace read models. Waiter cards never carry customer data."""
from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db.models import Count, Q, Prefetch
from django.urls import reverse
from django.utils import timezone

from .booking import business_date, booking_interval, working_interval
from . import menu_operations as menu_ops
from .models import GuestRequest, HallTable, MenuItem, MenuSection, ServiceOrder
from .shifts import assigned_resource_ids
from .venue import policy


FILTERS = [
    ("all", "Все"),
    ("waiting", "Ожидаются"),
    ("seated", "За столом"),
    ("bill", "Счёт"),
    ("review", "Нужен администратор"),
]


def waiter_workspace(request, now, assignments):
    assigned = assigned_resource_ids(request.user)
    day = business_date(now)
    rows = []
    counts = dict.fromkeys((key for key, _ in FILTERS), 0)
    resource_states = {pk: set() for pk in assigned}
    # Fetch only attributes necessary for service. No contact fields are selected.
    bookings = (GuestRequest.objects.filter(visit_date=day)
                .filter(Q(table_id__in=assigned) | Q(extra_tables__pk__in=assigned))
                .exclude(status__in=("completed", "cancelled"))
                .distinct().select_related("table").prefetch_related("extra_tables")
                .only("pk", "service", "table", "table__label", "table__is_active", "table__kind",
                      "status", "shift_state", "visit_date", "visit_time", "guests",
                      "duration_minutes", "updated_at", "is_walkin"))
    current = timezone.localtime(now).replace(tzinfo=None)
    open_tickets = set(ServiceOrder.objects.filter(state="open",visit__visit_date=day).values_list("visit_id",flat=True))
    for item in bookings:
        resources = ([item.table] if item.table_id else []) + list(item.extra_tables.all())
        resource_ids = {t.pk for t in resources}
        fully_assigned = bool(item.table_id and resource_ids and resource_ids.issubset(assigned))
        live = item.shift_state in ("seated", "bill")
        eligible = item.status == "confirmed" or (item.status == "in_progress" and live)
        state = item.shift_state if live else "waiting"
        for pk in resource_ids & assigned:
            resource_states[pk].add(state)
        reason = ""
        if not fully_assigned:
            reason = "Не все столы этой брони закреплены за вами."
        elif not eligible:
            reason = "Требуется подтверждение администратора."
        group = "review" if reason else state
        interval = booking_interval(item)
        rows.append({
            "id": item.pk, "version": item.updated_at.isoformat(),
            "table_label": " + ".join(t.label for t in resources),
            "table_id": next((t.pk for t in resources if t.pk in assigned), None),
            "group": group,
            "state_label": {"waiting": "Ожидаются", "seated": "За столом", "bill": "Счёт"}[state],
            "reason": reason, "can_arrive": not reason and not live,
            "can_bill": not reason and item.shift_state == "seated",
            "can_seated": not reason and item.shift_state == "bill",
            "can_free": not reason and live and item.pk not in open_tickets,
            "can_order": not reason and live,
            "order_open": item.pk in open_tickets,
            "service": item.get_service_display(), "walkin": item.is_walkin,
            "guests": item.guests, "visit_time": item.visit_time,
            "night": bool(item.visit_time and item.visit_time.hour < 4),
            "duration": item.duration_label,
            "late": bool(not live and interval and interval[0] < current),
            "_start": interval[0] if interval else None,
        })
        counts["all"] += 1
        counts[group] += 1
    # Live service and checks appear before waiting reservations; keep nocturnal order.
    order = {"bill": 0, "seated": 1, "review": 2, "waiting": 3}
    rows.sort(key=lambda r: (order[r["group"]], r["_start"] is None, r["_start"], r["id"]))
    selected = request.GET.get("service_filter", "all")
    if selected not in counts:
        selected = "all"
    if selected != "all":
        rows = [r for r in rows if r["group"] == selected]
    # One row per assigned resource, with factual current state, not inferred freedom.
    for a in assignments:
        states = resource_states.get(a.table_id, set())
        if "bill" in states:
            a.service_status = "Счёт"
        elif "seated" in states:
            a.service_status = "Гости за столом"
        elif "waiting" in states:
            a.service_status = "Есть бронь сегодня"
        else:
            a.service_status = "Нет активных броней сегодня"
    return {
        "service_filters": [(key, label, counts[key]) for key, label in FILTERS],
        "service_filter": selected,
        "service_rows": rows,
        "service_counts": counts,
        "service_return": reverse("workspace") + ("?service_filter=" + selected if selected != "all" else ""),
    }


def manager_workspace(shifts, day):
    regular = GuestRequest.objects.regular()
    today = regular.filter(visit_date=day).exclude(status__in=("cancelled", "completed"))
    counts = regular.aggregate(new=Count("pk", filter=Q(status="new")))
    active = today.aggregate(
        today=Count("pk"),
        unplaced=Count("pk", filter=Q(table__isnull=True)),
    )
    queue = regular.filter(status="new").order_by("created_at", "pk").only(
        "pk", "name", "service", "visit_date", "visit_time", "guests", "created_at")[:8]
    live = GuestRequest.objects.filter(visit_date=day, shift_state__in=("seated", "bill")).exclude(status__in=("completed", "cancelled"))
    occupied = set(live.values_list("table_id", flat=True)) | set(live.values_list("extra_tables__pk", flat=True))
    occupied.discard(None)
    active_tables = set(HallTable.objects.filter(is_active=True, kind__in=("table", "zone")).values_list("pk", flat=True))
    # Operational workload, not employee performance. One reservation counted once per
    # waiter; partial assignment is explicit and guest counts cover fully assigned reservations only.
    owners = {}
    waiter_load = {}
    for shift in shifts:
        if shift.position != "Официант":
            continue
        resources = {a.table_id for a in shift.active_assignments if a.table_id in active_tables}
        waiter_load[shift.pk] = {"resources": len(resources), "occupied": len(resources & occupied),
            "bookings": 0, "live": 0, "guests": 0, "split": 0}
        owners.update({pk: shift.pk for pk in resources})
    if owners:
        visits = (GuestRequest.objects.filter(visit_date=day).exclude(status__in=("completed", "cancelled"))
            .filter(Q(table_id__in=owners) | Q(extra_tables__pk__in=owners)).distinct()
            .only("pk", "table", "guests", "shift_state")
            .prefetch_related(Prefetch("extra_tables", queryset=HallTable.objects.only("pk"))))
        for visit in visits:
            ids = {visit.table_id, *(r.pk for r in visit.extra_tables.all())}
            participants = {owners[pk] for pk in ids if pk in owners}
            for shift_id in participants:
                row = waiter_load[shift_id]
                row["bookings"] += 1
                row["live"] += int(visit.shift_state in ("seated", "bill"))
                if not visit.table_id or any(owners.get(pk) != shift_id for pk in ids):
                    row["split"] += 1
                else:
                    row["guests"] += visit.guests or 0
    for shift in shifts:
        shift.load = waiter_load.get(shift.pk)
    return {
        "manager_counts": {**counts, **active, "occupied": len(occupied & active_tables),
                           "open_shifts": len(shifts), "overdue": sum(s.overdue for s in shifts),
                           "available_resources": len(active_tables)},
        "manager_queue": queue,
    }



def chief_workspace(day):
    schedule = working_interval(day)
    return {
        "chief_control": {
            "online_enabled": policy().online_enabled,
            "opening": schedule[0].strftime("%H:%M") if schedule else None,
            "closing": schedule[1].strftime("%H:%M") if schedule else None,
            "closing_next": bool(schedule and schedule[1].date() != day),
            "accounts": get_user_model().objects.filter(is_staff=True, is_active=True).count(),
            "stopped": MenuItem.objects.filter(menu_ops.PUBLISHED & menu_ops.EFFECTIVE_STOP).count(),
        }
    }


def bartender_workspace(request):
    items = list(MenuItem.objects.filter(is_visible=True, section__is_visible=True, section__group__is_visible=True)
                 .select_related("section__group").order_by(
                     "section__group__position", "section__position", "position", "pk"))
    counts = {"total": len(items), "stopped": sum(i.effective_stopped for i in items),
              "low": sum(i.stock_state == "low" for i in items), "empty": sum(i.stock_state == "empty" for i in items)}
    counts["available"] = counts["total"] - counts["stopped"]
    q = request.GET.get("q", "").strip()[:120]
    state = request.GET.get("menu_status", "all" if q else "stopped")
    if state not in ("all", "stopped", "available", "low", "empty"):
        state = "stopped"
    section = request.GET.get("section", "")
    section_id = None
    if section.isascii() and section.isdigit() and len(section) <= 15:
        section_id = int(section)
    needle = q.casefold().replace("ё", "е")
    rows = [i for i in items if
            (state == "all" or (state in ("stopped", "available") and i.effective_stopped == (state == "stopped")) or state == i.stock_state)
            and (not section_id or i.section_id == section_id)
            and (not needle or needle in (i.name + " " + i.section.title + " " + i.description).casefold().replace("ё", "е"))]
    # Allowlisted search parameters only, and use the exact same return for stop/resume.
    clean = {"menu_status": state}
    if q:
        clean["q"] = q
    if section_id:
        clean["section"] = str(section_id)
    from urllib.parse import urlencode
    page = Paginator(rows, 24).get_page(request.GET.get("page"))
    query = urlencode(clean)
    menu_return = reverse("workspace") + "?" + urlencode({**clean, "page": page.number})
    return {
        "menu_counts": counts, "menu_q": q, "menu_status": state,
        "stock_access": menu_ops.can_stock(request.user), "can_stop": menu_ops.can_stop(request.user),
        "menu_section": section_id,
        "menu_sections": MenuSection.objects.filter(
            is_visible=True, group__is_visible=True).select_related("group").order_by("group__position", "position", "pk"),
        "page": page, "querystring": query, "menu_return": menu_return,
    }
