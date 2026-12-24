"""Hall layout, bookings and table service actions."""
import json
from datetime import timedelta
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from .db_transactions import operational_write
from django.db.models.deletion import ProtectedError
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.cache import never_cache
from .booking import CLOSED, assigned_table_ids, business_date, occupied_tables
from .hall_data import hall_snapshot_data, hall_version, selected_day
from .forms import HallTableForm
from .models import ChangeLog, GuestRequest, HallTable, ServiceOrder
from .service_orders import has_open_order
from .occupancy import sync_occupancy
from .shifts import assigned_resource_ids, release_unavailable_resource
from .staff_navigation import allowed_return_to
from .request_common import CHANGE_REQUESTS, VIEW_HALL, CHANGE_HALL, SERVE_HALL, safe_pk, manual_conflict, conflict_override_log, staff_perm_required, log_change, changed_fields, redirect_back, version_of, stale_action


@staff_perm_required(VIEW_HALL)
@require_GET
@never_cache
def hall(request):
    now = timezone.localtime()
    day = selected_day(request, business_date(now))
    data = hall_snapshot_data(request, day, now)
    return render(request, "operations/hall.html", {
        "hall_data": data, "day": day, "is_today": data["isToday"],
        "prev_day": day - timedelta(days=1), "next_day": day + timedelta(days=1),
        "booked_count": len(data["bookings"]), "unassigned_count": len(data["unassigned"]),
    })


@staff_perm_required(VIEW_HALL)
@require_GET
@never_cache
def hall_snapshot(request):
    """JSON только для сотрудников; не кэшируется, так как содержит данные заявок."""
    now = timezone.localtime()
    day = selected_day(request, business_date(now))
    return JsonResponse(hall_snapshot_data(request, day, now))


class HallSaveError(Exception):
    pass


@staff_perm_required(CHANGE_HALL)
@require_POST
def hall_save(request):
    """Сохраняет схему целиком одной транзакцией: либо всё, либо ничего."""
    try:
        payload = json.loads(request.body.decode("utf-8"))
        rows, deleted = payload["tables"], payload.get("deleted", [])
        if not isinstance(rows, list) or not isinstance(deleted, list) or len(rows) > 300 or len(deleted) > 300:
            raise ValueError
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, RecursionError):
        return JsonResponse({"ok": False, "error": "Некорректные данные."}, status=400)

    created = changed = removed = 0
    try:
        with operational_write():
            version = payload.get("version")
            if version != hall_version(HallTable.objects.all()):
                return JsonResponse({"ok": False, "error": "Схема уже изменена другим сотрудником. Обновите страницу."}, status=409)
            if any(type(pk) is not int or safe_pk(pk) is None for pk in deleted):
                raise HallSaveError("Некорректный идентификатор объекта.")
            seen = set()
            for pk in deleted:
                table = HallTable.objects.filter(pk=pk).first()
                if table is None:
                    continue
                if ServiceOrder.objects.filter(state="open").filter(Q(visit__table=table)|Q(visit__extra_tables=table)).exists():
                    raise HallSaveError("Сначала закройте внутренний заказ на этом объекте.")
                if GuestRequest.objects.filter(Q(table=table) | Q(extra_tables=table)).exclude(status__in=CLOSED).exists():
                    raise HallSaveError(f"«{table.label}» используется в активных заявках. Скройте объект вместо удаления.")
                try:
                    table.delete()
                except ProtectedError:
                    raise HallSaveError(f"«{table.label}» связан с историей смен. Скройте объект вместо удаления.") from None
                removed += 1
            for raw in rows:
                if not isinstance(raw, dict):
                    raise HallSaveError("Некорректные данные.")
                pk = raw.get("id")
                instance = None
                if pk is not None and type(pk) is not int:
                    raise HallSaveError("Некорректный идентификатор объекта.")
                if type(pk) is int:
                    if safe_pk(pk) is None or pk in seen:
                        raise HallSaveError("Некорректный или повторный идентификатор объекта.")
                    seen.add(pk)
                    instance = HallTable.objects.filter(pk=pk).first()
                    if instance is None:
                        raise HallSaveError("Схема устарела: обновите страницу и повторите.")
                # Старые клиенты редактора не передают новое поле: сохраняем имеющуюся настройку.
                if "online_service" not in raw and instance is not None:
                    raw = {**raw, "online_service": instance.online_service}
                form = HallTableForm(raw, instance=instance)
                if not form.is_valid():
                    errors = "; ".join(e for errs in form.errors.values() for e in errs)
                    raise HallSaveError(f"«{raw.get('label') or 'Без названия'}»: {errors}")
                if instance is None:
                    form.save()
                    created += 1
                elif form.has_changed():
                    updated = form.save()
                    release_unavailable_resource(updated)
                    changed += 1
            if created or changed or removed:
                log_change(request, None, ChangeLog.Action.UPDATED,
                           f"Изменена схема зала: добавлено {created}, изменено {changed}, удалено {removed}")
    except HallSaveError as error:
        return JsonResponse({"ok": False, "error": str(error)}, status=400)

    return JsonResponse({"ok": True, "created": created, "changed": changed, "removed": removed})


@staff_perm_required(CHANGE_REQUESTS)
@require_POST
@operational_write()
def set_request_table(request, pk):
    """Назначает заявке стол/зону (пустое значение — снять со стола)."""
    item = get_object_or_404(GuestRequest.objects.select_for_update(), pk=pk)
    if stale_action(request, item):
        return redirect_back(request, reverse("hall"))
    before = GuestRequest.objects.get(pk=pk)
    if item.status in CLOSED:
        messages.error(request, "Закрытую заявку нельзя рассаживать. Сначала измените статус в карточке.")
        return redirect_back(request, reverse("hall"))
    raw = request.POST.get("table", "")
    table = None
    if raw:
        table = HallTable.objects.filter(
            pk=safe_pk(raw), is_active=True,
            kind__in=[HallTable.Kind.TABLE, HallTable.Kind.ZONE]).first()
        if table is None:
            messages.error(request, "Такой стол выбрать нельзя.")
            return redirect_back(request, reverse("hall"))
    if has_open_order(item.pk) and (table.pk if table else None) != item.table_id:
        messages.error(request, "Сначала закройте внутренний заказ, затем измените размещение.")
        return redirect_back(request, reverse("hall"))
    if table and item.shift_state and item.status not in CLOSED:
        target_ids = assigned_table_ids(item) - {item.table_id} | {table.pk}
        if occupied_tables(target_ids, item.visit_date, exclude_pk=item.pk):
            messages.error(request, "Нельзя пересадить гостей за фактически занятый стол.")
            return redirect_back(request, reverse("hall"))
    warning = None
    if table and table.pk != item.table_id:
        target_ids = assigned_table_ids(item) - {item.table_id} | {table.pk}
        warning, blocked = manual_conflict(request, item, target_ids)
        if blocked:
            messages.error(request, warning + " Подтвердите пересечение и повторите действие.")
            return redirect_back(request, reverse("hall"))
    item.table = table
    if table is None:
        item.extra_tables.clear()
        item.shift_state = ""
    else:
        item.extra_tables.remove(table)
    item.save(update_fields=["table", "shift_state", "updated_at"])
    sync_occupancy(item)
    changes = changed_fields(before, item, [("table", "Стол / зона")])
    if changes:
        log_change(request, item, ChangeLog.Action.UPDATED, f"Заявка №{item.pk}: изменён стол", changes)
    if table:
        messages.success(request, f"Заявка №{item.pk} размещена: {table.label}.")
        if warning:
            conflict_override_log(request, item, warning)
            messages.warning(request, warning)
    else:
        messages.success(request, f"Заявка №{item.pk} снята со стола.")
    return redirect_back(request, reverse("hall"))


@staff_perm_required(SERVE_HALL)
@require_POST
@operational_write()
def hall_seat(request):
    """Действия смены: гость без брони, состояние стола, объединение столов."""
    post = request.POST
    action = post.get("action")
    full_access = request.user.has_perm(CHANGE_REQUESTS)
    if not full_access and action not in ("wait", "seated", "bill", "free"):
        raise PermissionDenied("Официант может только обслуживать назначенный стол.")
    target = allowed_return_to(post.get("return_to"), ("workspace", "dashboard"))
    back = redirect(target) if target else redirect_back(request, reverse("hall"))
    table = None
    if safe_pk(post.get("table")):
        table = HallTable.objects.filter(pk=safe_pk(post["table"]), is_active=True,
                                         kind__in=[HallTable.Kind.TABLE, HallTable.Kind.ZONE]).first()
    now = timezone.localtime()

    if action == "walkin":
        guests = post.get("guests", "")
        busy = table and occupied_tables({table.pk}, business_date(now))
        if not table or busy or not guests.isascii() or not guests.isdigit() or len(guests) > 3 or not 1 <= int(guests) <= 300:
            messages.error(request, "Не удалось посадить гостей: проверьте, свободен ли стол, и число людей.")
            return back
        item = GuestRequest(
            service="table", name="Гость без брони", phone="", is_walkin=True, visit_date=business_date(now),
            visit_time=now.time().replace(second=0, microsecond=0), guests=int(guests), table=table,
            status=GuestRequest.Status.CONFIRMED, shift_state="seated", assigned_to=request.user)
        warning, blocked = manual_conflict(request, item)
        if blocked:
            messages.error(request, warning + " Подтвердите пересечение и повторите посадку.")
            return back
        item.save()
        sync_occupancy(item)
        log_change(request, item, ChangeLog.Action.CREATED, f"Гости без брони за столом «{table.label}»")
        conflict_override_log(request, item, warning)
        if warning:
            messages.warning(request, warning + " Проверьте, успеют ли гости освободить стол.")
        return back

    pk = post.get("request", "")
    item = get_object_or_404(GuestRequest.objects.select_for_update(), pk=safe_pk(pk))
    if not full_access:
        assigned = assigned_resource_ids(request.user)
        if not assigned_table_ids(item).issubset(assigned):
            raise PermissionDenied("Стол не закреплён за вашей открытой сменой.")
        if (item.visit_date != business_date(now) or (item.status != "confirmed" and not (item.status == "in_progress" and item.shift_state in ("seated", "bill")))
                or not item.table_id or not item.table.is_active):
            raise PermissionDenied("Разрешено обслуживание подтверждённых броней текущей смены.")
        if action in ("wait", "bill", "free") and item.shift_state not in ("seated", "bill"):
            raise PermissionDenied("Сначала отметьте приход гостей.")
        if post.get("version") != version_of(item):
            messages.error(request, "Запись изменена. Обновите схему зала.")
            return back
    if stale_action(request, item):
        return back
    if item.status in CLOSED or not item.table_id:
        messages.error(request, "Заявка закрыта или не размещена за столом.")
        return back
    if action in ("join", "wait", "free") and has_open_order(item.pk):
        messages.error(request, "Сначала завершите внутренний заказ. Стол остаётся за текущим визитом.")
        return back
    if action == "join" and table and item.table_id and table.pk != item.table_id:
        if item.extra_tables.filter(pk=table.pk).exists():
            item.extra_tables.remove(table)
            summary = f"Заявка №{item.pk}: отсоединён стол «{table.label}»"
        else:
            if item.shift_state and occupied_tables({table.pk}, item.visit_date, exclude_pk=item.pk):
                messages.error(request, "Нельзя присоединить фактически занятый стол.")
                return back
            warning, blocked = manual_conflict(request, item, assigned_table_ids(item) | {table.pk})
            if blocked:
                messages.error(request, warning + " Подтвердите пересечение и повторите действие.")
                return back
            item.extra_tables.add(table)
            summary = f"Заявка №{item.pk}: присоединён стол «{table.label}»"
            if warning:
                conflict_override_log(request, item, warning)
                messages.warning(request, warning)
        item.save(update_fields=["updated_at"])
    elif action in ("wait", "seated", "bill", "free"):
        if item.visit_date != business_date(now):
            messages.error(request, "Обслуживать стол можно только в текущую смену.")
            return back
        if action in ("seated", "bill") and occupied_tables(assigned_table_ids(item), item.visit_date, exclude_pk=item.pk):
            messages.error(request, "Стол уже занят другими гостями. Сначала освободите или измените стол.")
            return back
        item.shift_state = action if action in ("seated", "bill") else ""
        if action == "free":
            item.status = GuestRequest.Status.COMPLETED
        elif item.status in ("new", "completed"):
            item.status = GuestRequest.Status.CONFIRMED
        item.save(update_fields=["shift_state", "status", "updated_at"])
        label = {"wait": "ждём", "seated": "гости пришли", "bill": "счёт", "free": "стол свободен"}[action]
        summary = f"Заявка №{item.pk}: {label}"
    else:
        messages.error(request, "Действие не выполнено.")
        return back
    sync_occupancy(item)
    log_change(request, item, ChangeLog.Action.UPDATED, summary)
    return back
