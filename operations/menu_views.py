"""Редактор меню: разграничение ролей, CSRF, журнал и защита от устаревших правок."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from .db_transactions import operational_write
from django.db.models import Count, Prefetch
from urllib.parse import urlencode
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .menu_forms import MenuGroupForm, MenuItemForm, MenuSectionForm
from .models import ChangeLog, MenuGroup, MenuItem, MenuItemEvent, MenuPhoto, MenuSection
from . import menu_operations as ops
from .roles import CHIEF, staff_role
from .request_common import safe_pk
from .request_common import log_change, staff_perm_required
from .staff_navigation import allowed_return_to

VIEW_MENU = "operations.view_menuitem"
STOP_MENU = "operations.set_menu_stoplist"
TYPES = {
    "group": (MenuGroup, MenuGroupForm, "раздел"),
    "section": (MenuSection, MenuSectionForm, "категорию"),
    "item": (MenuItem, MenuItemForm, "блюдо"),
}


def model_type(kind):
    if kind not in TYPES:
        raise Http404
    return TYPES[kind]


def permission(model, action):
    return f"operations.{action}_{model._meta.model_name}"


def has_permission(request, model, action):
    if staff_role(request.user) != CHIEF or not request.user.has_perm(permission(model, action)):
        raise PermissionDenied("У вас нет права изменять этот объект меню.")


def filter_id(value):
    return int(value) if value and value.isascii() and value.isdigit() and len(value) <= 15 else None


def audit_value(value):
    if isinstance(value, bool):
        return "Да" if value else "Нет"
    return str(value) if value is not None and value != "" else "—"


def log_menu(request, action, summary, changes=None):
    log_change(request, None, action, ("Меню: " + summary)[:255], changes)


def return_catalog(request):
    """Return only to an internal allowlisted catalog/workspace."""
    target = allowed_return_to(request.POST.get("return_to"), ("staff_menu", "workspace", "dashboard"))
    return redirect(target or reverse("staff_menu"))


@never_cache
@staff_perm_required(VIEW_MENU)
@require_GET
def staff_menu(request):
    q = request.GET.get("q", "").strip()[:180]
    group_id = filter_id(request.GET.get("group"))
    section_id = filter_id(request.GET.get("section"))
    status = request.GET.get("status", "")
    stock_access = ops.can_stock(request.user)
    if status not in ("available", "stopped", "hidden") + (("low", "empty", "untracked") if stock_access else ()):
        status = ""
    # Отдельные счётчики отражают реальную публикацию, включая видимость родителей.
    items = list(MenuItem.objects.select_related("section__group").order_by(
        "section__group__position", "section__group_id", "section__position", "section_id", "position", "pk"))
    counts = {"total": len(items), "available": 0, "stopped": 0, "hidden": 0, "low": 0, "empty": 0, "untracked": 0}
    filtered = []
    for item in items:
        state = item.menu_state
        counts[state] += 1
        if item.published and item.stock_state in ("low", "empty", "untracked"):
            counts[item.stock_state] += 1
        if status in ("low", "empty", "untracked"):
            if not item.published or item.stock_state != status:
                continue
        elif status and status != state:
            continue
        if group_id and item.section.group_id != group_id:
            continue
        if section_id and item.section_id != section_id:
            continue
        if q and q.casefold().replace("ё", "е") not in (item.name + " " + item.description).casefold().replace("ё", "е"):
            continue
        filtered.append(item)
    page = Paginator(filtered, 24).get_page(request.GET.get("page"))
    querystring = request.GET.copy()
    querystring.pop("page", None)
    return render(request, "operations/menu_list.html", {
        "page": page, "total": len(filtered), "counts": counts, "q": q, "status": status,
        "groups": MenuGroup.objects.all(), "group_id": group_id,
        "sections": MenuSection.objects.select_related("group").order_by("group__position", "group_id", "position", "pk"),
        "section_id": section_id, "querystring": querystring.urlencode(),
        "stock_access": stock_access, "can_stop": ops.can_stop(request.user), "can_bulk_catalog": ops.can_catalog(request.user),
        "can_report": staff_role(request.user) == CHIEF and request.user.has_perm("operations.view_analytics"),
    })


@never_cache
@staff_perm_required(VIEW_MENU)
@require_GET
def staff_menu_structure(request):
    groups = MenuGroup.objects.prefetch_related(Prefetch("sections", queryset=MenuSection.objects.annotate(
        item_count=Count("items"))))
    return render(request, "operations/menu_structure.html", {"groups": groups})


@never_cache
@staff_perm_required(VIEW_MENU)
@require_http_methods(["GET", "POST"])
def staff_menu_edit(request, kind, pk=None):
    model, form_class, label = model_type(kind)
    has_permission(request, model, "change" if pk is not None else "add")
    redirect_name = "staff_menu" if kind == "item" else "staff_menu_structure"
    # На GET нет блокировки записи; POST проверяет версию и сохраняет всё в одной транзакции.
    if request.method == "GET":
        obj = get_object_or_404(model, pk=pk) if pk is not None else model()
        initial = {}
        if pk is None and kind == "item":
            initial["section"] = filter_id(request.GET.get("section"))
        elif pk is None and kind == "section":
            initial["group"] = filter_id(request.GET.get("group"))
        form = form_class(instance=obj, initial=initial)
        return render(request, "operations/menu_edit.html", {
            "form": form, "object": obj, "kind": kind, "label": label, "back_url": reverse(redirect_name)})
    with operational_write():
        obj = get_object_or_404(model.objects.select_for_update(), pk=pk) if pk is not None else model()
        if pk is not None and request.POST.get("version") != obj.updated_at.isoformat():
            form = form_class(instance=obj)
            return render(request, "operations/menu_edit.html", {
                "form": form, "object": obj, "kind": kind, "label": label, "back_url": reverse(redirect_name),
                "conflict": "Ваши изменения не сохранены: запись уже изменена другим сотрудником. Показаны актуальные данные."}, status=409)
        actor = ops.current_actor(request)
        if staff_role(actor) != CHIEF or not actor.has_perm(permission(model, "change" if pk is not None else "add")):
            raise PermissionDenied
        # ModelForm обновляет instance даже при проверке, поэтому запоминаем исходные значения заранее.
        field_names = form_class.Meta.fields
        old = {field: audit_value(getattr(obj, field)) for field in field_names} if pk is not None else {}
        old_photo = obj.photo_hash if kind == "item" else ""
        if kind == "item":
            old_price = obj.price if pk is not None else None
            old_stop, old_visible = obj.is_stopped, obj.is_visible
            old_section_id = obj.section_id
            old_section_label = str(obj.section) if old_section_id else ""
        form = form_class(request.POST, request.FILES, instance=obj)
        valid = form.is_valid()
        if valid and kind == "item" and old_stop and obj.stock_quantity == 0 and not form.cleaned_data["is_stopped"]:
            form.add_error("is_stopped", "Нельзя снять ручной стоп при нулевом остатке. Сначала пополните позицию.")
            valid = False
        if valid:
            saved = form.save(commit=False)
            photo = form.cleaned_data.get("photo_upload") if kind == "item" else None
            if kind == "item" and form.cleaned_data.get("remove_photo"):
                saved.photo_hash = ""
            if photo:
                saved.photo_hash = photo[1]
            saved.save()
            if kind == "item":
                if old_price != saved.price:
                    ops.record(saved, actor, "price", "price", old_price, saved.price)
                if old_stop != saved.is_stopped:
                    ops.record(saved, actor, "stop", "stop" if saved.is_stopped else "resume", int(old_stop), int(saved.is_stopped))
                if pk is not None and old_visible != saved.is_visible:
                    ops.record(saved, actor, "visibility", "show" if saved.is_visible else "hide", int(old_visible), int(saved.is_visible))
                if old_section_id and old_section_id != saved.section_id:
                    ops.record(saved, actor, "category", "move", details={"before_label": old_section_label, "after_label": str(saved.section)})
            if photo:
                MenuPhoto.objects.update_or_create(item=saved, defaults={"data": photo[0]})
            elif kind == "item" and form.cleaned_data.get("remove_photo"):
                MenuPhoto.objects.filter(item=saved).delete()
            changes = {}
            if pk is not None:
                for field in field_names:
                    value = audit_value(getattr(saved, field))
                    if old[field] != value:
                        changes[str(form.fields[field].label)] = {"было": old[field], "стало": value}
            if kind == "item" and saved.photo_hash != old_photo:
                changes["Фотография"] = {"было": "Есть" if old_photo else "Нет",
                                          "стало": "Обновлена" if saved.photo_hash else "Удалена"}
            log_menu(request, ChangeLog.Action.CREATED if pk is None else ChangeLog.Action.UPDATED,
                     ("Создано: " if pk is None else "Изменено: ") + str(saved), changes)
            messages.success(request, "Изменения сохранены. Меню на сайте обновлено.")
            return redirect(redirect_name)
    return render(request, "operations/menu_edit.html", {
        "form": form, "object": obj, "kind": kind, "label": label, "back_url": reverse(redirect_name)}, status=400)


@never_cache
@staff_perm_required(VIEW_MENU)
@require_http_methods(["GET", "POST"])
def staff_menu_delete(request, kind, pk):
    model, _, label = model_type(kind)
    has_permission(request, model, "delete")
    redirect_name = "staff_menu" if kind == "item" else "staff_menu_structure"
    with operational_write():
        obj = get_object_or_404(model.objects.select_for_update(), pk=pk)
        children = obj.sections.exists() if kind == "group" else obj.items.exists() if kind == "section" else False
        if request.method == "POST":
            actor = ops.current_actor(request)
            if staff_role(actor) != CHIEF or not actor.has_perm(permission(model, "delete")):
                raise PermissionDenied
            if request.POST.get("version") != obj.updated_at.isoformat():
                messages.error(request, "Запись уже изменена. Повторите операцию.")
                return redirect(redirect_name)
            if children:
                messages.error(request, "Нельзя удалить непустой раздел или категорию. Перенесите содержимое или скройте его.")
                return redirect(redirect_name)
            name = str(obj)
            obj.delete()
            log_menu(request, ChangeLog.Action.UPDATED, "Удалено: " + name)
            messages.success(request, "Запись удалена.")
            return redirect(redirect_name)
        return render(request, "operations/menu_delete.html", {
            "object": obj, "label": label, "children": children, "version": obj.updated_at.isoformat(),
            "back_url": reverse(redirect_name)})


@never_cache
@staff_perm_required(STOP_MENU)
@require_POST
def staff_menu_stop(request, pk):
    if request.POST.get("state") not in ("stop", "resume"):
        return HttpResponseBadRequest("Некорректное действие.")
    with operational_write():
        actor = ops.current_actor(request)
        if not ops.can_stop(actor):
            raise PermissionDenied
        item = get_object_or_404(MenuItem.objects.select_for_update(), pk=pk)
        if request.POST.get("version") != item.updated_at.isoformat():
            messages.error(request, "Блюдо уже изменено. Обновите список и повторите.")
            return return_catalog(request)
        try:
            changed = ops.change_manual_stop(item, actor, request.POST["state"] == "stop")
        except ValueError as exc:
            messages.error(request, str(exc))
            return return_catalog(request)
        if changed:
            log_menu(request, ChangeLog.Action.UPDATED,
                     ("В стоп-лист: " if item.is_stopped else "Возвращено в меню: ") + item.name)
            messages.success(request, "Стоп-лист обновлён.")
    return return_catalog(request)


@never_cache
@require_GET
def menu_photo(request, pk, digest):
    photo = get_object_or_404(MenuPhoto, item_id=pk, item__photo_hash=digest, item__is_visible=True,
                              item__section__is_visible=True, item__section__group__is_visible=True)
    return HttpResponse(bytes(photo.data), content_type="image/jpeg")


@never_cache
@staff_perm_required(VIEW_MENU)
@require_GET
def staff_menu_photo(request, pk):
    photo = get_object_or_404(MenuPhoto, item_id=pk)
    return HttpResponse(bytes(photo.data), content_type="image/jpeg")


@never_cache
@staff_perm_required(VIEW_MENU)
@require_POST
def staff_menu_bulk(request):
    action = request.POST.get("action")
    if not (ops.can_stop(request.user) or ops.can_catalog(request.user)):
        raise PermissionDenied
    if action in ("hide", "show", "move") and not ops.can_catalog(request.user):
        raise PermissionDenied
    if action in ("stop", "resume") and not ops.can_stop(request.user):
        raise PermissionDenied
    if action not in ("stop", "resume", "hide", "show", "move") or request.POST.get("confirm_bulk") != "1":
        messages.error(request, "Выберите и подтвердите массовую операцию.")
        return return_catalog(request)
    raw = request.POST.getlist("selection")
    if not raw or len(raw) > ops.MAX_BULK:
        messages.error(request, f"Выберите от 1 до {ops.MAX_BULK} позиций.")
        return return_catalog(request)
    versions = {}
    for value in raw:
        item_id, sep, version = value.partition("|")
        pk = safe_pk(item_id)
        if not pk or not sep or not version or len(version) > 50 or pk in versions:
            messages.error(request, "Некорректный выбор. Обновите список.")
            return return_catalog(request)
        versions[pk] = version
    with operational_write():
        actor = ops.current_actor(request)
        if action in ("stop", "resume"):
            if not ops.can_stop(actor):
                raise PermissionDenied
        elif not ops.can_catalog(actor):
            raise PermissionDenied
        items = list(MenuItem.objects.select_for_update().filter(pk__in=versions).order_by("pk"))
        if len(items) != len(versions) or any(versions[item.pk] != item.updated_at.isoformat() for item in items):
            messages.error(request, "Одна из позиций удалена или изменена. Ничего не сохранено; обновите список.")
            return return_catalog(request)
        if action == "resume" and any(item.stock_quantity == 0 for item in items):
            messages.error(request, "Среди выбранных есть нулевые остатки. Ничего не изменено; сначала пополните их.")
            return return_catalog(request)
        if action == "move":
            destination = safe_pk(request.POST.get("target_section"))
            target = MenuSection.objects.select_related("group").filter(pk=destination).first() if destination else None
            if target is None:
                messages.error(request, "Выберите существующую категорию. Ничего не изменено.")
                return return_catalog(request)
        changed = 0
        for item in items:
            if action in ("stop", "resume"):
                changed += ops.change_manual_stop(item, actor, action == "stop")
            elif action in ("hide", "show"):
                changed += ops.change_visibility(item, actor, action == "show")
            else:
                changed += ops.change_category(item, actor, target)
        if changed:
            log_menu(request, ChangeLog.Action.UPDATED, f"Массовая операция {action}: изменено {changed} из {len(items)}")
        messages.success(request, f"Массовая операция выполнена. Изменено позиций: {changed}.")
    return return_catalog(request)


def stock_page(request, item, *, errors=None, status=200):
    events = MenuItemEvent.objects.filter(item_ref=item.pk, item=item, kind__in=("stock", "stop")).select_related("actor")
    page = Paginator(events, 20).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "operations/menu_stock.html", {
        "item": item, "page": page, "errors": errors or [],
        "can_configure": ops.can_configure(request.user), "querystring": query.urlencode(),
    }, status=status)


@never_cache
@staff_perm_required(ops.STOCK_PERMISSION)
@require_http_methods(["GET", "POST"])
def staff_menu_stock(request, pk):
    if not ops.can_stock(request.user):
        raise PermissionDenied
    if request.method == "GET":
        return stock_page(request, get_object_or_404(MenuItem.objects.select_related("section__group"), pk=pk))
    with operational_write():
        actor = ops.current_actor(request)
        if not ops.can_stock(actor):
            raise PermissionDenied
        item = get_object_or_404(MenuItem.objects.select_for_update().select_related("section__group"), pk=pk)
        form = ops.StockForm(request.POST)
        if request.POST.get("version") != item.updated_at.isoformat():
            return stock_page(request, item, errors=["Позиция уже изменена. Показан актуальный остаток. Повторите операцию."], status=409)
        if not form.is_valid():
            return stock_page(request, item, errors=[error for errors in form.errors.values() for error in errors], status=400)
        try:
            changed = ops.apply_stock(item, actor, form.cleaned_data)
        except ValueError as exc:
            return stock_page(request, item, errors=[str(exc)], status=400)
        if changed:
            log_menu(request, ChangeLog.Action.UPDATED, f"Учёт порций: {item.name}")
        messages.success(request, "Остаток и история обновлены." if changed else "Остаток не изменился.")
        return redirect("staff_menu_stock", pk=pk)


@never_cache
@staff_perm_required("operations.view_analytics")
@require_GET
def staff_menu_report(request):
    if staff_role(request.user) != CHIEF or not request.user.has_perm(VIEW_MENU):
        raise PermissionDenied
    rows = ops.availability_counts()
    keys = ("total", "available", "stopped", "hidden", "manual_only", "empty_only", "both", "low", "untracked", "tracked")
    summary = {key: sum(row[key] for row in rows) for key in keys}
    items = MenuItemEvent.objects.select_related("actor", "item")
    kind = request.GET.get("kind", "")
    kind = kind if kind in MenuItemEvent.Kind.values else ""
    if kind:
        items = items.filter(kind=kind)
    item_ref = safe_pk(request.GET.get("item"))
    if item_ref:
        items = items.filter(item_ref=item_ref)
    page = Paginator(items, 30).get_page(request.GET.get("page"))
    query = urlencode({key: value for key, value in (("kind", kind), ("item", item_ref)) if value})
    return render(request, "operations/menu_report.html", {
        "rows": rows, "summary": summary, "page": page, "kind": kind, "kinds": MenuItemEvent.Kind.choices,
        "item_ref": item_ref, "querystring": query,
    })
