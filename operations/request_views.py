"""Staff request list, edits, export, assignment and audit."""
from .service_orders import has_open_order, LIVE_STATUSES
import csv
from datetime import timedelta
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from .db_transactions import operational_write
from django.db.models import Count, F, Q
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_time
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.cache import never_cache
from .booking import CLOSED, assigned_table_ids, booking_interval, business_date, describe_conflict, occupied_tables, strict_booking_error, table_conflicts
from .forms import GuestRequestForm, StatusForm
from .models import BookingNotice, ChangeLog, DURATION_CHOICES, GuestRequest, HallTable
from .occupancy import sync_occupancy
from .request_common import VIEW_REQUESTS, CHANGE_REQUESTS, EXPORT_REQUESTS, VIEW_LOG, VIEW_HALL, manual_conflict, conflict_override_log, staff_perm_required, log_change, changed_fields, csv_safe, redirect_back, version_of, stale_action
from .public_views import status_url


PRESETS = [
    ("new", "Новые"), ("today", "Сегодня"), ("week", "7 дней"),
    ("unassigned", "Без ответственного"), ("banquets", "Банкеты"),
]


SORTS = {"created": "-created_at", "visit": None}

def preset_filter(preset, today):
    """Q-условия для быстрых фильтров. Используются и для списка, и для счётчиков."""
    not_cancelled = ~Q(status=GuestRequest.Status.CANCELLED)
    return {
        "new": Q(status=GuestRequest.Status.NEW),
        "today": Q(visit_date=today) & not_cancelled,
        "week": Q(visit_date__gte=today, visit_date__lte=today + timedelta(days=6)) & not_cancelled,
        "unassigned": Q(assigned_to__isnull=True) & ~Q(status__in=CLOSED),
        "banquets": Q(service=GuestRequest.Service.BANQUET) & ~Q(status__in=CLOSED),
    }.get(preset)


def filtered_requests(request):
    """Единая фильтрация для списка и CSV-экспорта."""
    items = GuestRequest.objects.regular().select_related("assigned_to")
    status = request.GET.get("status", "")
    service = request.GET.get("service", "")
    query = request.GET.get("q", "").strip()
    def read_date(key):
        raw = request.GET.get(key, "")
        if not raw:
            return None
        day = parse_date(raw)
        if day is None:
            raise ValueError("Некорректная дата.")
        return day
    date_from = read_date("date_from")
    date_to = read_date("date_to")
    if date_from and date_to and date_from > date_to:
        raise ValueError("Начало периода позже его окончания.")
    preset = preset_filter(request.GET.get("preset", ""), business_date())
    if preset is not None:
        items = items.filter(preset)
    if status:
        items = items.filter(status=status)
    if service:
        items = items.filter(service=service)
    if date_from:
        items = items.filter(visit_date__gte=date_from)
    if date_to:
        items = items.filter(visit_date__lte=date_to)
    if query:
        items = items.filter(
            Q(name__icontains=query) | Q(phone__icontains=query)
            | Q(comment__icontains=query) | Q(staff_note__icontains=query)
        )
    return items


def greeting():
    hour = timezone.localtime().hour
    if 5 <= hour < 12:
        return "Доброе утро"
    if 12 <= hour < 18:
        return "Добрый день"
    if 18 <= hour < 23:
        return "Добрый вечер"
    return "Доброй ночи"


@login_required
@never_cache
def dashboard(request):
    if not request.user.is_staff:
        raise PermissionDenied
    if not request.user.has_perm(VIEW_REQUESTS):
        if request.user.has_perm(VIEW_HALL):
            return redirect("hall")
        if request.user.has_perm("operations.view_menuitem"):
            return redirect("staff_menu")
        raise PermissionDenied("Назначьте сотруднику одну должность.")
    today = business_date()
    queryset = GuestRequest.objects.regular()
    counts = queryset.aggregate(
        new_count=Count("pk", filter=Q(status=GuestRequest.Status.NEW)),
        today_count=Count("pk", filter=preset_filter("today", today)),
        upcoming_count=Count("pk", filter=Q(visit_date__gte=today) & ~Q(status=GuestRequest.Status.CANCELLED)),
        banquet_count=Count("pk", filter=Q(service=GuestRequest.Service.BANQUET, status__in=["new", "confirmed", "in_progress"])),
        unassigned_count=Count("pk", filter=preset_filter("unassigned", today)),
    )
    context = {
        "greeting": greeting(),
        "today": today,
        **counts,
        "today_requests": queryset.filter(preset_filter("today", today)).select_related("assigned_to").order_by(F("visit_time").asc(nulls_last=True))[:15],
        "attention_requests": queryset.filter(status=GuestRequest.Status.NEW).select_related("assigned_to").order_by("created_at")[:6],
        "recent_changes": ChangeLog.objects.select_related("actor", "request")[:8] if request.user.has_perm(VIEW_LOG) else None,
    }
    return render(request, "operations/dashboard.html", context)


@staff_perm_required(VIEW_REQUESTS)
@never_cache
def request_list(request):
    today = business_date()
    try:
        items = filtered_requests(request)
    except ValueError:
        return HttpResponseBadRequest("Некорректный диапазон дат. Вернитесь к списку и исправьте фильтр.")
    if request.GET.get("sort") == "visit":
        items = items.order_by(F("visit_date").asc(nulls_last=True), F("visit_time").asc(nulls_last=True), "pk")
    else:
        items = items.order_by("-created_at", "-pk")
    page = Paginator(items, 25).get_page(request.GET.get("page"))
    counts = GuestRequest.objects.regular().aggregate(**{
        key: Count("pk", filter=preset_filter(key, today)) for key, _ in PRESETS
    })
    query = request.GET.copy()
    query.pop("page", None)
    preset_query = request.GET.copy()
    preset_query.pop("page", None)
    preset_query.pop("preset", None)
    return render(request, "operations/request_list.html", {
        "page": page,
        "total": page.paginator.count,
        "presets": [(key, label, counts[key]) for key, label in PRESETS],
        "preset_filter": request.GET.get("preset", ""),
        "preset_query": preset_query.urlencode(),
        "querystring": query.urlencode(),
        "status_filter": request.GET.get("status", ""),
        "service_filter": request.GET.get("service", ""),
        "sort": request.GET.get("sort", "created"),
        "query": request.GET.get("q", "").strip(),
        "date_from": request.GET.get("date_from", ""),
        "date_to": request.GET.get("date_to", ""),
        "statuses": GuestRequest.Status.choices, "services": GuestRequest.Service.choices,
        "has_filters": any(request.GET.get(k) for k in ("q", "status", "service", "date_from", "date_to", "preset")),
    })


@staff_perm_required(EXPORT_REQUESTS)
@never_cache
def export_requests(request):
    try:
        items = filtered_requests(request).order_by("-created_at", "-pk")
    except ValueError:
        return HttpResponseBadRequest("Некорректный диапазон дат. Исправьте фильтр перед выгрузкой.")
    response = HttpResponse(content_type="text/csv; charset=utf-8-sig")
    response["Content-Disposition"] = 'attachment; filename="muller-hall-requests.csv"'
    writer = csv.writer(response, delimiter=";")
    writer.writerow(["Номер", "Создана", "Гость", "Телефон", "Услуга", "Дата визита", "Время", "Гостей", "Статус", "Ответственный", "Комментарий", "Заметка сотрудника"])
    for item in items.iterator(chunk_size=500):
        writer.writerow([
            item.pk,
            timezone.localtime(item.created_at).strftime("%d.%m.%Y %H:%M"),
            csv_safe(item.name), csv_safe(item.phone),
            item.get_service_display(), item.visit_date or "", item.visit_time or "",
            item.guests, item.get_status_display(), csv_safe(item.assigned_to or ""),
            csv_safe(item.comment), csv_safe(item.staff_note),
        ])
    log_change(request, None, ChangeLog.Action.UPDATED, "Выгрузка списка заявок в CSV")
    return response


@staff_perm_required(VIEW_REQUESTS)
@never_cache
@require_GET
def new_count(request):
    """Лёгкий ответ для проверки новых заявок в панели (раз в минуту), вместо загрузки всей страницы."""
    return JsonResponse({"new": GuestRequest.objects.regular().filter(status=GuestRequest.Status.NEW).count(),
                         "notices": BookingNotice.objects.exclude(read_by=request.user).count()
                         if request.user.has_perm("operations.view_bookingnotice") else 0})


DETAIL_FIELDS = [
    ("service", "Услуга"), ("name", "Имя гостя"), ("phone", "Телефон"),
    ("visit_date", "Дата посещения"), ("visit_time", "Время"),
    ("guests", "Количество гостей"), ("duration_minutes", "Продолжительность"),
    ("event_type", "Повод"), ("table", "Стол / зона"), ("comment", "Комментарий гостя"),
    ("staff_note", "Внутренняя заметка"), ("status", "Статус"),
    ("assigned_to", "Ответственный"),
]


@staff_perm_required(VIEW_REQUESTS)
@never_cache
def request_detail(request, pk):
    can_change = request.user.has_perm(CHANGE_REQUESTS)
    if request.method == "POST" and not can_change:
        raise PermissionDenied("Редактирование заявок недоступно для вашей роли.")
    stale = None
    if request.method == "POST":
        with operational_write():
            item = get_object_or_404(GuestRequest.objects.select_for_update(), pk=pk)
            if request.POST.get("version") != version_of(item):
                # Заявку успели изменить: ничего не сохраняем, показываем введённые данные и актуальную версию.
                last = item.change_logs.select_related("actor").first()
                stale = {"who": (last.actor.get_username() if last and last.actor else "другой сотрудник"),
                         "when": timezone.localtime(item.updated_at)}
                form = GuestRequestForm(request.POST, instance=GuestRequest.objects.get(pk=pk))
            else:
                before = GuestRequest.objects.get(pk=pk)
                form = GuestRequestForm(request.POST, instance=item)
                valid = form.is_valid()
                if valid and has_open_order(pk) and set(form.changed_data) & {"table", "visit_date", "visit_time", "guests", "service", "duration_minutes"}:
                    form.add_error(None, "Сначала закройте внутренний заказ, затем измените размещение, время или состав визита.")
                    valid = False
                if valid and before.cancellation_reason == GuestRequest.CancellationReason.NO_SHOW and set(form.changed_data) & {"visit_date", "visit_time"}:
                    form.add_error("visit_date", "Сначала верните заявку в работу, чтобы изменить дату или время отмеченной неявки.")
                    valid = False
                if (valid and item.table_id and before.shift_state and before.status not in CLOSED
                        and item.visit_date != before.visit_date):
                    form.add_error("visit_date", "Нельзя переносить дату фактически занятого стола. Сначала завершите обслуживание или снимите гостей со стола.")
                    valid = False
                if (valid and item.table_id and before.shift_state and before.status not in CLOSED
                        and item.table_id != before.table_id):
                    target_ids = assigned_table_ids(before) - {before.table_id} | {item.table_id}
                    if occupied_tables(target_ids, item.visit_date, exclude_pk=item.pk):
                        form.add_error("table", "Стол уже занят другими гостями.")
                        valid = False
                warning = None
                if valid and item.table_id and set(form.changed_data) & {"table", "visit_date", "visit_time", "duration_minutes"}:
                    target_ids = assigned_table_ids(before) - {before.table_id} | {item.table_id}
                    warning, blocked = manual_conflict(request, item, target_ids)
                    if blocked:
                        form.add_error("table", warning + " Подтвердите пересечение, если это намеренная рассадка.")
                        valid = False
                if valid:
                    saved = form.save(commit=False)
                    if not saved.table_id or not saved.visit_date:
                        saved.shift_state = ""
                    saved.save()
                    if not saved.table_id:
                        saved.extra_tables.clear()
                    else:
                        saved.extra_tables.remove(saved.table_id)
                    sync_occupancy(saved)
                    changes = changed_fields(before, saved, DETAIL_FIELDS)
                    if changes:
                        action = ChangeLog.Action.STATUS if "Статус" in changes else ChangeLog.Action.UPDATED
                        if "Ответственный" in changes and len(changes) == 1:
                            action = ChangeLog.Action.ASSIGNED
                        log_change(request, saved, action, f"Изменена заявка №{saved.pk}", changes)
                    conflict_override_log(request, saved, warning)
                    messages.success(request, "Изменения сохранены.")
                    return redirect("request_detail", pk=item.pk)
        item = get_object_or_404(GuestRequest.objects.select_related("assigned_to"), pk=pk)
    else:
        item = get_object_or_404(GuestRequest.objects.select_related("assigned_to"), pk=pk)
        form = GuestRequestForm(instance=item)
    if not can_change:
        for field in form.fields.values():
            field.disabled = True
    conflicts = [{"url": reverse("request_detail", args=[c.request.pk]), "text": describe_conflict(c), "unknown": c.unknown_time}
                 for c in table_conflicts(item)]
    return render(request, "operations/request_detail.html", {
        "item": item, "form": form, "can_change": can_change, "stale": stale, "version": version_of(item),
        "conflicts": conflicts,
        "guest_reminder": item.visit_reminders.filter(visit_date=item.visit_date, visit_time=item.visit_time).first(),
        "statuses": GuestRequest.Status.choices,
        "can_mark_no_show": can_change and can_mark_no_show(item),
        "staff_users": form.fields["assigned_to"].queryset,
        "history": item.change_logs.select_related("actor")[:10],
        "guest_status_link": request.build_absolute_uri(status_url(item)) if item.consent_at and not item.is_walkin and item.created_at >= timezone.now() - timedelta(days=120) else "",
    })


@staff_perm_required(CHANGE_REQUESTS)
@require_POST
@operational_write()
def update_request_status(request, pk):
    item = get_object_or_404(GuestRequest.objects.select_for_update(), pk=pk)
    if stale_action(request, item):
        return redirect_back(request, reverse("request_list"))
    before = GuestRequest.objects.get(pk=pk)
    # Поля, которых нет в POST, остаются прежними.
    data = {
        "status": request.POST.get("status", item.status),
        "assigned_to": request.POST.get("assigned_to", item.assigned_to_id or ""),
    }
    form = StatusForm(data, instance=item)
    if form.is_valid():
        saved = form.save(commit=False)
        fields = [name for name in ("status", "assigned_to") if name in request.POST]
        if saved.status != before.status:
            saved.cancellation_reason = (GuestRequest.CancellationReason.STAFF
                if saved.status == GuestRequest.Status.CANCELLED and not saved.is_walkin else "")
            fields.append("cancellation_reason")
        if saved.status != before.status and saved.status not in LIVE_STATUSES and has_open_order(pk):
            messages.error(request, "Сначала закройте внутренний заказ.")
            return redirect("request_detail", pk=pk)
        warning = None
        if saved.status != before.status and saved.status not in CLOSED and (
                before.status in CLOSED or saved.status == GuestRequest.Status.CONFIRMED):
            warning, blocked = manual_conflict(request, saved)
            if blocked:
                messages.error(request, warning + " Подтвердите пересечение в карточке заявки.")
                return redirect("request_detail", pk=pk)
        if (saved.status in CLOSED or before.status in CLOSED) and saved.shift_state:
            saved.shift_state = ""
            fields.append("shift_state")
        if fields:
            saved.save(update_fields=[*fields, "updated_at"])
            sync_occupancy(saved)
        changes = changed_fields(before, saved, [("status", "Статус"), ("assigned_to", "Ответственный"), ("cancellation_reason", "Вид отмены")])
        if changes:
            action = ChangeLog.Action.STATUS if "Статус" in changes else ChangeLog.Action.ASSIGNED
            log_change(request, saved, action, f"Обновлена заявка №{saved.pk}", changes)
        conflict_override_log(request, saved, warning)
        messages.success(request, "Статус и ответственный обновлены.")
    else:
        messages.error(request, "Не удалось обновить статус. Проверьте данные.")
    return redirect_back(request, reverse("request_list"))


NO_SHOW_GRACE_MINUTES = 30


def can_mark_no_show(item, now=None):
    if item.is_walkin or item.status != GuestRequest.Status.CONFIRMED or item.shift_state or has_open_order(item.pk):
        return False
    interval = booking_interval(item)
    current = timezone.localtime(now or timezone.now()).replace(tzinfo=None)
    return bool(interval and interval[0] + timedelta(minutes=NO_SHOW_GRACE_MINUTES) <= current
                and not item.occupancy_intervals.exists())


@staff_perm_required(CHANGE_REQUESTS)
@require_POST
@operational_write()
def mark_no_show(request, pk):
    # Re-check the current employee's access inside the common write gate.
    actor = get_object_or_404(get_user_model().objects.select_for_update(), pk=request.user.pk)
    if not actor.is_staff or not actor.is_active or not actor.has_perm(CHANGE_REQUESTS):
        raise PermissionDenied
    item = get_object_or_404(GuestRequest.objects.select_for_update(), pk=pk)
    if request.POST.get("confirm") != "yes" or request.POST.get("version") != version_of(item):
        messages.error(request, "Обновите заявку и подтвердите неявку.")
    elif not can_mark_no_show(item):
        messages.error(request, "Неявку можно отметить только для подтверждённой брони без посадки через 30 минут после начала.")
    else:
        previous = item.get_status_display()
        item.status = GuestRequest.Status.CANCELLED
        item.cancellation_reason = GuestRequest.CancellationReason.NO_SHOW
        item.save(update_fields=["status", "cancellation_reason", "updated_at"])
        sync_occupancy(item)
        log_change(request, item, ChangeLog.Action.STATUS, f"Отмечена неявка по заявке №{item.pk}", {
            "Статус": {"было": previous, "стало": item.get_status_display()},
            "Вид отмены": {"было": "—", "стало": item.get_cancellation_reason_display()}})
        messages.success(request, "Неявка отмечена. Бронь отменена, ресурс освобождён.")
    return redirect("request_detail", pk=pk)


@staff_perm_required(CHANGE_REQUESTS)
@require_POST
@operational_write()
def take_request(request, pk):
    """«Взять себе»: назначает текущего сотрудника, новая заявка переходит в статус «В работе»."""
    item = get_object_or_404(GuestRequest.objects.select_for_update(), pk=pk)
    before = GuestRequest.objects.get(pk=pk)
    if item.status in CLOSED:
        messages.error(request, "Закрытую заявку нельзя взять в работу.")
        return redirect_back(request, reverse("request_detail", args=[item.pk]))
    if item.assigned_to_id and item.assigned_to_id != request.user.pk:
        messages.error(request, f"Заявка уже у сотрудника {item.assigned_to}. Переназначить можно в карточке.")
        return redirect_back(request, reverse("request_detail", args=[item.pk]))
    if item.assigned_to_id == request.user.pk and item.status != GuestRequest.Status.NEW:
        # Repeated clicks must not invalidate an otherwise current detail form.
        messages.success(request, f"Заявка №{item.pk} уже закреплена за вами.")
        return redirect_back(request, reverse("request_detail", args=[item.pk]))
    item.assigned_to = request.user
    if item.status == GuestRequest.Status.NEW:
        item.status = GuestRequest.Status.IN_PROGRESS
    item.save(update_fields=["status", "assigned_to", "updated_at"])
    changes = changed_fields(before, item, [("status", "Статус"), ("assigned_to", "Ответственный")])
    if changes:
        action = ChangeLog.Action.STATUS if "Статус" in changes else ChangeLog.Action.ASSIGNED
        log_change(request, item, action, f"Заявку №{item.pk} взял в работу {request.user.get_username()}", changes)
    messages.success(request, f"Заявка №{item.pk} закреплена за вами.")
    return redirect_back(request, reverse("request_detail", args=[item.pk]))


@staff_perm_required(VIEW_LOG)
@never_cache
def change_log(request):
    entries = ChangeLog.objects.select_related("actor", "request")
    query = request.GET.get("q", "").strip()
    action = request.GET.get("action", "")
    if query:
        entries = entries.filter(Q(summary__icontains=query) | Q(actor__username__icontains=query) | Q(request__name__icontains=query))
    if action:
        entries = entries.filter(action=action)
    page = Paginator(entries, 50).get_page(request.GET.get("page"))
    qs = request.GET.copy()
    qs.pop("page", None)
    return render(request, "operations/change_log.html", {
        "page": page, "total": page.paginator.count, "querystring": qs.urlencode(),
        "query": query, "action_filter": action, "actions": ChangeLog.Action.choices,
    })


@staff_perm_required(CHANGE_REQUESTS)
@never_cache
def request_new(request):
    """Создание подтверждённой брони сотрудником; можно открыть прямо с выбранного стола."""
    initial = {"service": "table", "guests": 2}
    if request.method == "GET":
        try:
            requested_date = parse_date(request.GET.get("date", ""))
        except ValueError:
            requested_date = None
        try:
            requested_time = parse_time(request.GET.get("time", ""))
        except ValueError:
            requested_time = None
        table_id = request.GET.get("table", "")
        guests = request.GET.get("guests", "")
        duration = request.GET.get("duration", "")
        if guests.isascii() and guests.isdigit() and len(guests) <= 3 and 1 <= int(guests) <= 300:
            initial["guests"] = int(guests)
        if duration.isascii() and duration.isdigit() and len(duration) <= 3 and int(duration) in dict(DURATION_CHOICES):
            initial["duration_minutes"] = int(duration)
        if requested_date:
            initial["visit_date"] = requested_date
        if requested_time:
            initial["visit_time"] = requested_time
        if table_id.isascii() and table_id.isdigit() and len(table_id) <= 18:
            table = HallTable.objects.filter(pk=int(table_id), is_active=True,
                                             kind__in=[HallTable.Kind.TABLE, HallTable.Kind.ZONE]).first()
            if table:
                initial["table"] = table
    form = GuestRequestForm(request.POST if request.method == "POST" else None, initial=initial)
    if request.method == "POST":
        with operational_write():
            if form.is_valid():
                item = form.save(commit=False)
                item.status = GuestRequest.Status.CONFIRMED
                if request.GET.get("free") == "1":
                    error = strict_booking_error(item)
                    if error:
                        form.add_error("table", error)
                        return render(request, "operations/request_new.html", {"form": form, "free_mode": True})
                warning, blocked = manual_conflict(request, item)
                if blocked:
                    form.add_error("table", warning + " Подтвердите пересечение, если это намеренная рассадка.")
                    return render(request, "operations/request_new.html", {"form": form, "free_mode": False})
                item.save()
                log_change(request, item, ChangeLog.Action.CREATED, f"Сотрудник добавил бронь №{item.pk}")
                conflict_override_log(request, item, warning)
                messages.success(request, f"Бронь №{item.pk} создана и подтверждена.")
                if warning:
                    messages.warning(request, warning + " Проверьте рассадку перед подтверждением гостю.")
                return redirect("request_detail", pk=item.pk)
    return render(request, "operations/request_new.html", {"form": form, "free_mode": request.GET.get("free") == "1"})
