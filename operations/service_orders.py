"""Non-fiscal tickets. All writes are called under operational_write with a fresh actor."""
from collections import defaultdict
from decimal import Decimal
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from django.db.models import Q
from .booking import assigned_table_ids, business_date
from .models import HallTable, MenuItem, ServiceOrder, ServiceOrderLine, ServiceOrderEvent
from .roles import ADMIN, BARTENDER, CHIEF, WAITER, staff_role
from .shifts import assigned_resource_ids
from . import menu_operations as menu_ops

MAX_LINES = 150
ACTIVE_LINE_STATES = ("queued", "preparing", "ready", "served")
MANAGE_PERMISSION = "operations.manage_serviceorder"
VIEW_PERMISSION = "operations.view_serviceorder"
PREP_PERMISSION = "operations.prepare_serviceorder"
LIVE_STATUSES = ("confirmed", "in_progress")


class OrderError(ValueError):
    pass


def is_manager(user):
    return staff_role(user) in (CHIEF, ADMIN) and user.has_perm(MANAGE_PERMISSION)


def can_prepare(user):
    return staff_role(user) in (CHIEF, ADMIN, BARTENDER) and user.has_perm(PREP_PERMISSION)


def can_manage(user):
    return staff_role(user) in (CHIEF, ADMIN, WAITER, BARTENDER) and user.has_perm(MANAGE_PERMISSION)


def has_open_order(visit_id):
    return bool(visit_id and ServiceOrder.objects.filter(visit_id=visit_id, state="open").exists())


def visit_live(visit, today=None):
    if (visit is None or visit.visit_date != (today or business_date()) or visit.status not in LIVE_STATUSES
            or visit.shift_state not in ("seated", "bill") or not visit.table_id or not 1 <= visit.guests <= 300):
        return False
    ids = assigned_table_ids(visit)
    return bool(ids and HallTable.objects.filter(pk__in=ids, is_active=True, kind__in=("table", "zone")).count() == len(ids))


def waiter_visit_access(user, visit):
    return (staff_role(user) == WAITER and user.has_perm(MANAGE_PERMISSION) and user.has_perm(VIEW_PERMISSION)
            and visit_live(visit) and bool(assigned_table_ids(visit)) and assigned_table_ids(visit).issubset(assigned_resource_ids(user)))


def may_view(user, visit):
    return (is_manager(user) and user.has_perm(VIEW_PERMISSION)) or waiter_visit_access(user, visit) or (staff_role(user) == BARTENDER and can_manage(user) and user.has_perm(VIEW_PERMISSION) and visit_live(visit))


def may_operate(user, order):
    if not may_view(user, order.visit):
        raise PermissionDenied
    if order.state != "open":
        raise OrderError("Заказ уже закрыт.")


def need_live(order):
    if not visit_live(order.visit):
        raise OrderError("Добавление и отправка доступны только для фактически обслуживаемого визита текущей рабочей даты.")


def event(order, actor, action, description, line=None):
    ServiceOrderEvent.objects.create(order=order, actor=actor, line=line, action=action, description=description[:240])


def touch(order):
    order.revision += 1
    order.save(update_fields=["revision", "updated_at"])


def open_ticket(visit, user):
    if not may_view(user, visit):
        raise PermissionDenied
    existing = ServiceOrder.objects.filter(visit=visit).first()
    if existing:
        return existing, False
    if not visit_live(visit):
        raise OrderError("Сначала отметьте приход гостей на текущую рабочую дату.")
    tables = [visit.table.label] + list(visit.extra_tables.order_by("pk").values_list("label", flat=True))
    order = ServiceOrder.objects.create(visit=visit, table_label=" + ".join(tables)[:240],
        business_day=visit.visit_date, guest_count=visit.guests, created_by=user)
    event(order,user,"open","Открыт внутренний заказ")
    return order, True


def add_line(order, actor, menu_item, quantity, guest_no):
    may_operate(actor, order)
    need_live(order)
    if not 1 <= quantity <= 99 or not 0 <= guest_no <= order.guest_count:
        raise OrderError("Укажите допустимое количество и номер гостя.")
    if order.lines.count() >= MAX_LINES:
        raise OrderError("Достигнут предел строк заказа.")
    if not menu_item.published or menu_item.effective_stopped or menu_item.price is None:
        raise OrderError("Позиция недоступна или её цена не задана.")
    row = ServiceOrderLine.objects.create(order=order, menu_item=menu_item, menu_item_ref=menu_item.pk,
        item_name=menu_item.name, unit_price=menu_item.price, quantity=quantity, guest_no=guest_no)
    event(order, actor, "add", "Добавлен черновик позиции", row)
    touch(order)
    return row


def send_drafts(order, actor):
    may_operate(actor, order)
    need_live(order)
    rows = list(order.lines.select_for_update().filter(state="draft"))
    if not rows:
        raise OrderError("Нет черновиков для отправки.")
    demand = defaultdict(int)
    for row in rows:
        if not row.menu_item_id:
            raise OrderError("Позиция удалена из меню. Отмените этот черновик.")
        demand[row.menu_item_id] += row.quantity
    items = {item.pk:item for item in MenuItem.objects.select_for_update().select_related("section__group").filter(pk__in=demand).order_by("pk")}
    for row in rows:
        item = items.get(row.menu_item_id)
        if not item or not item.published or item.effective_stopped or item.price is None:
            raise OrderError("Позиция недоступна: " + row.item_name)
        if item.price != row.unit_price or item.name != row.item_name:
            raise OrderError("Позиция или цена изменились. Отмените черновик и добавьте позицию заново: " + row.item_name)
    for pk, quantity in demand.items():
        item = items[pk]
        if item.stock_quantity is not None and item.stock_quantity < quantity:
            raise OrderError("Недостаточно порций: " + item.name)
    # No writes occur before every row has been validated.
    now = timezone.now()
    for pk, quantity in demand.items():
        item = items[pk]
        if item.stock_quantity is not None:
            previous_state, before = item.stock_state, item.stock_quantity
            item.stock_quantity -= quantity
            item.save(update_fields=["stock_quantity","updated_at"])
            menu_ops.record(item,actor,"stock","order_send",before,item.stock_quantity,{"order_id":order.pk,"quantity":quantity})
            menu_ops.notify_stock_transition(item,previous_state)
    for row in rows:
        row.state = "queued"
        row.sent_at = now
        row.stock_debited = items[row.menu_item_id].stock_quantity is not None
    ServiceOrderLine.objects.bulk_update(rows,["state","sent_at","stock_debited"])
    event(order,actor,"send",f"Отправлено строк: {len(rows)}")
    touch(order)


def change_line(order, actor, row, action, *, guest_no=None, quantity=None, confirm=False):
    if row.order_id != order.pk:
        raise PermissionDenied
    if order.state != "open":
        raise OrderError("Заказ уже закрыт.")
    if action in ("prepare","ready"):
        if not can_prepare(actor):
            raise PermissionDenied
        previous, target = ("queued","preparing") if action=="prepare" else ("preparing","ready")
        if row.state != previous:
            raise OrderError("Состояние позиции изменилось.")
        row.state=target
        description="Начато приготовление" if action=="prepare" else "Позиция готова"
    else:
        may_operate(actor,order)
        if action=="serve":
            if row.state!="ready":
                raise OrderError("Подать можно только готовую позицию.")
            row.state="served"
            description="Позиция подана"
        elif action=="void":
            if row.state=="draft":
                description="Черновик отменён"
            elif row.state in ("queued","preparing","ready") and (is_manager(actor) or staff_role(actor) == BARTENDER):
                if not confirm:
                    raise OrderError("Подтвердите отмену отправленной позиции. Остаток не возвращается автоматически.")
                description="Отменена отправленная позиция; остаток не возвращён"
            else:
                raise OrderError("Отмена недоступна. Отправленные позиции отменяет администратор или бармен; поданные неизменяемы.")
            row.state="void"
        elif action=="quantity":
            need_live(order)
            if row.state != "draft" or quantity is None or not 1 <= quantity <= 99:
                raise OrderError("Количество можно изменить только в черновике (1–99).")
            if row.quantity == quantity:
                return
            row.quantity = quantity
            row.save(update_fields=["quantity"])
            event(order,actor,"quantity","Изменено количество в черновике",row)
            touch(order)
            return
        elif action=="guest":
            if row.state=="void" or guest_no is None or not 0 <= guest_no <= order.guest_count:
                raise OrderError("Номер гостя недопустим.")
            if row.guest_no==guest_no:
                return
            row.guest_no=guest_no
            row.save(update_fields=["guest_no"])
            event(order,actor,"guest","Изменена принадлежность позиции в счёте",row)
            touch(order)
            return
        else:
            raise OrderError("Неизвестная операция.")
    row.save(update_fields=["state"])
    event(order,actor,action,description,row)
    touch(order)


def close_ticket(order,actor,confirm):
    may_operate(actor,order)
    if not confirm:
        raise OrderError("Подтвердите закрытие внутреннего заказа.")
    if order.lines.exclude(state__in=("served","void")).exists():
        raise OrderError("Сначала завершите подачу или отмените оставшиеся позиции.")
    order.state="closed" if order.lines.filter(state="served").exists() else "void"
    order.closed_by=actor
    order.closed_at=timezone.now()
    order.revision+=1
    order.save(update_fields=["state","closed_by","closed_at","revision","updated_at"])
    event(order,actor,"close","Заказ закрыт без регистрации платежа")


def bill_rows(lines, guest_count):
    """Exact kopeck allocation: explicit guest + equal split of common portions."""
    zero=Decimal("0.00")
    amounts=[0]*guest_count
    common=0
    draft=zero
    for line in lines:
        if line.state=="draft":
            draft+=line.subtotal
        elif line.state in ACTIVE_LINE_STATES:
            cents=int(line.subtotal*100)
            if 1 <= line.guest_no <= guest_count:
                amounts[line.guest_no-1]+=cents
            else:
                common+=cents
    share,remainder=divmod(common,guest_count)
    return {
        "draft_total":draft, "common_total":Decimal(common)/100,
        "total":Decimal(sum(amounts)+common)/100,
        "guests":[{"number":i+1,"assigned":Decimal(amount)/100,
                   "common":Decimal(share+(i<remainder))/100,
                   "total":Decimal(amount+share+(i<remainder))/100} for i,amount in enumerate(amounts)],
    }
