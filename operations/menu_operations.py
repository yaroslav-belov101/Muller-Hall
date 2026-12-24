"""Stock, availability and change-history invariants for the menu.

Balances count portions of individual menu positions, not ingredients or sales.
All mutating callers hold operational_write, check the version, and audit atomically.
"""
from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import Count, F, Q

from .models import MenuItem, MenuItemEvent, StaffNotice
from .roles import ADMIN, BARTENDER, CHIEF, staff_role

STOCK_PERMISSION = "operations.manage_menu_stock"
CONFIG_PERMISSION = "operations.configure_menu_stock"
STOP_PERMISSION = "operations.set_menu_stoplist"
MAX_STOCK = 1000000
MAX_BULK = 50

PUBLISHED = Q(is_visible=True, section__is_visible=True, section__group__is_visible=True)
EFFECTIVE_STOP = Q(is_stopped=True) | Q(stock_quantity=0)
EMPTY = Q(stock_quantity=0)
LOW = Q(stock_quantity__gt=0, stock_quantity__lte=F("stock_threshold"))
TRACKED = Q(stock_quantity__isnull=False)


def permitted(user, permission, roles):
    return staff_role(user) in roles and user.has_perm(permission)


def can_stock(user):
    return permitted(user, STOCK_PERMISSION, (CHIEF, ADMIN, BARTENDER))


def can_configure(user):
    return permitted(user, CONFIG_PERMISSION, (CHIEF, ADMIN))


def can_stop(user):
    return permitted(user, STOP_PERMISSION, (CHIEF, ADMIN, BARTENDER))


def can_catalog(user):
    return permitted(user, "operations.change_menuitem", (CHIEF,))


def current_actor(request):
    """Call inside write gate: role changes and menu changes serialize together."""
    actor = get_user_model().objects.filter(pk=request.user.pk, is_active=True, is_staff=True).first()
    if actor is None:
        raise PermissionDenied
    return actor


def record(item, actor, kind, action, before=None, after=None, details=None):
    return MenuItemEvent.objects.create(
        item=item, item_ref=item.pk, item_name=item.name, actor=actor,
        kind=kind, action=action, before_value=before, after_value=after, details=details or {},
    )


def change_manual_stop(item, actor, stop):
    if not stop and item.stock_quantity == 0:
        raise ValueError("Нельзя вернуть позицию с нулевым остатком. Сначала пополните её.")
    if item.is_stopped == stop:
        return False
    old = item.is_stopped
    item.is_stopped = stop
    item.save(update_fields=["is_stopped", "updated_at"])
    record(item, actor, "stop", "stop" if stop else "resume", int(old), int(stop))
    return True


def change_visibility(item, actor, visible):
    if item.is_visible == visible:
        return False
    old = item.is_visible
    item.is_visible = visible
    item.save(update_fields=["is_visible", "updated_at"])
    record(item, actor, "visibility", "show" if visible else "hide", int(old), int(visible))
    return True


def change_category(item, actor, section):
    if item.section_id == section.pk:
        return False
    previous = str(item.section)
    item.section = section
    item.save(update_fields=["section", "updated_at"])
    record(item, actor, "category", "move", details={"before_label": previous, "after_label": str(section)})
    return True


class StockForm(forms.Form):
    action = forms.ChoiceField(choices=[(v, v) for v in ("enable", "threshold", "disable", "receive", "consume", "count")])
    version = forms.CharField(max_length=50)
    quantity = forms.IntegerField(min_value=0, max_value=MAX_STOCK, required=False)
    threshold = forms.IntegerField(min_value=0, max_value=MAX_STOCK, required=False)
    confirm_disable = forms.BooleanField(required=False)

    def clean(self):
        data = super().clean()
        action = data.get("action")
        if action in ("enable", "receive", "consume", "count") and data.get("quantity") is None:
            self.add_error("quantity", "Введите количество порций.")
        if action in ("receive", "consume") and data.get("quantity") == 0:
            self.add_error("quantity", "Количество должно быть больше нуля.")
        if action in ("enable", "threshold") and data.get("threshold") is None:
            self.add_error("threshold", "Укажите порог.")
        if action == "disable" and not data.get("confirm_disable"):
            self.add_error("confirm_disable", "Подтвердите отключение учёта.")
        return data


def notify_stock_transition(item, previous):
    current = item.stock_state
    # Notify once on entering low from healthy/unknown, or reaching zero.
    # A refill from zero to low remains visible as low without a second alert.
    crossing = (current == "empty" and previous != "empty") or (
        current == "low" and previous in ("untracked", "ok"))
    if not crossing or not item.published:
        return
    candidates = get_user_model().objects.filter(is_staff=True, is_active=True).filter(
        Q(is_superuser=True) | Q(groups__name__in=(CHIEF, ADMIN, BARTENDER))).distinct()
    message = (f"Меню: {item.name} — " + ("остаток исчерпан." if current == "empty" else
                f"малый остаток: {item.stock_quantity} порц. (порог {item.stock_threshold})."))[:255]
    StaffNotice.objects.bulk_create([StaffNotice(recipient=user, message=message)
                                    for user in candidates if can_stock(user)], batch_size=100)


def apply_stock(item, actor, data):
    action = data["action"]
    previous_state = item.stock_state
    old_qty, old_threshold = item.stock_quantity, item.stock_threshold
    if action in ("enable", "threshold", "disable") and not can_configure(actor):
        raise PermissionDenied
    if action == "enable":
        if old_qty is not None:
            raise ValueError("Учёт уже включён.")
        new_qty, new_threshold = data["quantity"], data["threshold"]
    elif old_qty is None:
        raise ValueError("Сначала включите учёт остатков.")
    elif action == "disable":
        new_qty = new_threshold = None
    elif action == "threshold":
        new_qty, new_threshold = old_qty, data["threshold"]
    else:
        new_threshold = old_threshold
        quantity = data["quantity"]
        if action == "receive":
            new_qty = old_qty + quantity
        elif action == "consume":
            new_qty = old_qty - quantity
        else:
            new_qty = quantity
        if not 0 <= new_qty <= MAX_STOCK:
            raise ValueError("Остаток должен быть от 0 до 1 000 000 порций. Проверьте количество.")
    if (new_qty, new_threshold) == (old_qty, old_threshold) and action != "count":
        return False
    item.stock_quantity, item.stock_threshold = new_qty, new_threshold
    item.save(update_fields=["stock_quantity", "stock_threshold", "updated_at"])
    record(item, actor, "stock", action, old_qty, new_qty,
           {"threshold_before": old_threshold, "threshold_after": new_threshold})
    notify_stock_transition(item, previous_state)
    return True


def availability_counts():
    # Hidden items are not counted as public stops or public stock warnings.
    fields = {
        "total": Count("pk"),
        "available": Count("pk", filter=PUBLISHED & ~EFFECTIVE_STOP),
        "stopped": Count("pk", filter=PUBLISHED & EFFECTIVE_STOP),
        "hidden": Count("pk", filter=~PUBLISHED),
        "manual_only": Count("pk", filter=PUBLISHED & Q(is_stopped=True) & ~EMPTY),
        "empty_only": Count("pk", filter=PUBLISHED & Q(is_stopped=False) & EMPTY),
        "both": Count("pk", filter=PUBLISHED & Q(is_stopped=True) & EMPTY),
        "low": Count("pk", filter=PUBLISHED & LOW),
        "untracked": Count("pk", filter=PUBLISHED & ~TRACKED),
        "tracked": Count("pk", filter=PUBLISHED & TRACKED),
    }
    # ~Q(stock_quantity=0) includes NULL through Django's null-aware negation.
    return list(MenuItem.objects.order_by().values(
        "section_id", "section__title", "section__group_id", "section__group__title",
    ).annotate(**fields).order_by("section__group__position", "section__group_id", "section__position", "section_id"))
