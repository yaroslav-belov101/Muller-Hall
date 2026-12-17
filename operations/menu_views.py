"""Редактор меню: разграничение ролей, CSRF, журнал и защита от устаревших правок."""
from urllib.parse import urlsplit

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Prefetch
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .menu_forms import MenuGroupForm, MenuItemForm, MenuSectionForm
from .models import ChangeLog, MenuGroup, MenuItem, MenuPhoto, MenuSection
from .views import log_change, staff_perm_required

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
    if not request.user.has_perm(permission(model, action)):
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
    """Только локальный список меню, без возможности переадресации на внешний сайт."""
    target = request.POST.get("return_to", "")
    try:
        parts = urlsplit(target)
        if (len(target) <= 2000 and not parts.scheme and not parts.netloc and not parts.fragment
                and parts.path == reverse("staff_menu") and not any(c in target for c in "\r\n\\")):
            return redirect(target)
    except ValueError:
        pass
    return redirect("staff_menu")


@never_cache
@staff_perm_required(VIEW_MENU)
@require_GET
def staff_menu(request):
    q = request.GET.get("q", "").strip()[:180]
    group_id = filter_id(request.GET.get("group"))
    section_id = filter_id(request.GET.get("section"))
    status = request.GET.get("status", "")
    if status not in ("available", "stopped", "hidden"):
        status = ""
    # Отдельные счётчики отражают реальную публикацию, включая видимость родителей.
    items = list(MenuItem.objects.select_related("section__group").order_by(
        "section__group__position", "section__group_id", "section__position", "section_id", "position", "pk"))
    counts = {"total": len(items), "available": 0, "stopped": 0, "hidden": 0}
    filtered = []
    for item in items:
        state = "hidden" if not item.published else "stopped" if item.is_stopped else "available"
        counts[state] += 1
        if status and status != state:
            continue
        if group_id and item.section.group_id != group_id:
            continue
        if section_id and item.section_id != section_id:
            continue
        if q and q.casefold().replace("ё", "е") not in (item.name + " " + item.description).casefold().replace("ё", "е"):
            continue
        item.menu_state = state
        filtered.append(item)
    page = Paginator(filtered, 24).get_page(request.GET.get("page"))
    querystring = request.GET.copy()
    querystring.pop("page", None)
    return render(request, "operations/menu_list.html", {
        "page": page, "total": len(filtered), "counts": counts, "q": q, "status": status,
        "groups": MenuGroup.objects.all(), "group_id": group_id,
        "sections": MenuSection.objects.select_related("group").order_by("group__position", "group_id", "position", "pk"),
        "section_id": section_id, "querystring": querystring.urlencode(),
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
    with transaction.atomic():
        obj = get_object_or_404(model.objects.select_for_update(), pk=pk) if pk is not None else model()
        if pk is not None and request.POST.get("version") != obj.updated_at.isoformat():
            form = form_class(instance=obj)
            return render(request, "operations/menu_edit.html", {
                "form": form, "object": obj, "kind": kind, "label": label, "back_url": reverse(redirect_name),
                "conflict": "Ваши изменения не сохранены: запись уже изменена другим сотрудником. Показаны актуальные данные."}, status=409)
        # ModelForm обновляет instance даже при проверке, поэтому запоминаем исходные значения заранее.
        field_names = form_class.Meta.fields
        old = {field: audit_value(getattr(obj, field)) for field in field_names} if pk is not None else {}
        old_photo = obj.photo_hash if kind == "item" else ""
        form = form_class(request.POST, request.FILES, instance=obj)
        if form.is_valid():
            saved = form.save(commit=False)
            photo = form.cleaned_data.get("photo_upload") if kind == "item" else None
            if kind == "item" and form.cleaned_data.get("remove_photo"):
                saved.photo_hash = ""
            if photo:
                saved.photo_hash = photo[1]
            saved.save()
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
    with transaction.atomic():
        obj = get_object_or_404(model.objects.select_for_update(), pk=pk)
        children = obj.sections.exists() if kind == "group" else obj.items.exists() if kind == "section" else False
        if request.method == "POST":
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
    with transaction.atomic():
        item = get_object_or_404(MenuItem.objects.select_for_update(), pk=pk)
        if request.POST.get("version") != item.updated_at.isoformat():
            messages.error(request, "Блюдо уже изменено. Обновите список и повторите.")
            return return_catalog(request)
        new_state = request.POST["state"] == "stop"
        if item.is_stopped != new_state:
            old = item.is_stopped
            item.is_stopped = new_state
            item.save(update_fields=["is_stopped", "updated_at"])
            log_menu(request, ChangeLog.Action.UPDATED,
                     ("В стоп-лист: " if new_state else "Возвращено в меню: ") + item.name,
                     {"Стоп-лист": {"было": audit_value(old), "стало": audit_value(new_state)}})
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
