"""Пересечения броней по столам. Логика живёт здесь, чтобы её использовали и карточка заявки, и схема зала."""
from collections import namedtuple
from datetime import date, datetime, timedelta, time

from django.db.models import Q
from django.utils import timezone

from .models import GuestRequest

CLOSED = ("completed", "cancelled")
NIGHT_HOURS = 4  # время до 04:00 относится к ночи предыдущего дня (как в схеме зала)



def business_date(moment=None):
    """«Сегодня» для заведения: до 04:00 ещё идёт вчерашний вечер (пт и сб работаем до 02:00)."""
    moment = timezone.localtime(moment) if moment else timezone.localtime()
    day = moment.date()
    return day - timedelta(days=1) if moment.hour < NIGHT_HOURS else day


def working_interval(day):
    """Номинальная рабочая смена заведения; ночь относится к предыдущей дате."""
    from .venue import interval
    return interval(day)


def public_visit_error(day, visit_time, *, banquet=False, duration_minutes=None, horizon=None, now=None):
    """Проверка рабочего дня и времени начала публичной заявки."""
    now = timezone.localtime(now) if now else timezone.localtime()
    if not day:
        return "Укажите дату посещения."
    if not 2 <= day.year <= 9998:
        return "Выберите корректную дату посещения."
    today = business_date(now)
    if day < today:
        return "Дата посещения уже прошла."
    if horizon is not None and day > today + timedelta(days=horizon):
        return f"Заявки принимаются на ближайшие {horizon} дней."
    shift = working_interval(day)
    if shift is None:
        return "Заведение закрыто в выбранный день."
    if not visit_time:
        return None if banquet else "Укажите время посещения."
    start = datetime.combine(day, visit_time)
    if visit_time.hour < NIGHT_HOURS:
        start += timedelta(days=1)
    if not shift[0] <= start < shift[1]:
        return "Выберите время в пределах графика работы заведения."
    if start < now.replace(tzinfo=None, second=0, microsecond=0):
        return "Время посещения уже прошло."
    if duration_minutes is not None and start + timedelta(minutes=duration_minutes) > shift[1]:
        return "Посещение должно закончиться до закрытия заведения. Выберите более раннее время или меньшую длительность."
    return None


def occupied_tables(table_ids, day, *, exclude_pk=None):
    """Фактически занятые столы, включая дополнительные. Вызывать в транзакции записи."""
    if not table_ids or not day:
        return False
    return (GuestRequest.objects
            .filter(Q(table_id__in=table_ids) | Q(extra_tables__in=table_ids),
                    visit_date=day, shift_state__in=["seated", "bill"])
            .exclude(status__in=CLOSED).exclude(pk=exclude_pk).exists())


def assigned_table_ids(item):
    return {pk for pk in [item.table_id, *item.extra_tables.values_list("pk", flat=True)] if pk}


Conflict = namedtuple("Conflict", "request unknown_time")


def booking_interval(item):
    """(начало, конец) брони или None, если не указаны дата или время."""
    if not (item.visit_date and item.visit_time) or not 2 <= item.visit_date.year <= 9998:
        return None
    start = datetime.combine(item.visit_date, item.visit_time)
    if item.visit_time.hour < NIGHT_HOURS:
        start += timedelta(days=1)
    return start, start + timedelta(minutes=item.effective_duration)


def table_conflicts(item, table_ids=None):
    """Другие активные заявки на те же столы, которые пересекаются с item по времени.
    Если у одной из заявок нет времени, она считается возможным конфликтом в тот же день (unknown_time)."""
    if not item.visit_date or not 2 <= item.visit_date.year <= 9998 or item.status in CLOSED:
        return []
    if table_ids is None:
        table_ids = assigned_table_ids(item) if item.pk else {item.table_id} - {None}
    if not table_ids:
        return []
    day = item.visit_date
    others = (GuestRequest.objects
              .filter(Q(table_id__in=table_ids) | Q(extra_tables__in=table_ids),
                      visit_date__range=(day - timedelta(days=1), day + timedelta(days=1)))
              .exclude(pk=item.pk).exclude(status__in=CLOSED).distinct()
              .order_by("visit_date", "visit_time", "pk"))
    mine = booking_interval(item)
    result = []
    for other in others:
        theirs = booking_interval(other)
        if mine and theirs:
            if mine[0] < theirs[1] and theirs[0] < mine[1]:
                result.append(Conflict(other, False))
        elif other.visit_date == day:
            result.append(Conflict(other, True))
        elif mine or theirs:
            # Unknown time covers the whole business day, including after midnight.
            known, unknown_day = (mine, other.visit_date) if mine else (theirs, day)
            unknown_start = datetime.combine(unknown_day, time(NIGHT_HOURS))
            if known[0] < unknown_start + timedelta(days=1) and unknown_start < known[1]:
                result.append(Conflict(other, True))
    return result


def describe_conflict(conflict):
    other = conflict.request
    interval = booking_interval(other)
    when = f"{interval[0]:%H:%M}–{interval[1]:%H:%M}" if interval else "время не указано"
    return f"{when} · {other.name}"


def conflict_message(item, conflicts):
    if not conflicts:
        return None
    parts = "; ".join(describe_conflict(c) for c in conflicts)
    return f"На выбранных или присоединённых столах уже есть заявки, пересекающиеся по времени: {parts}."



def strict_booking_error(item, now=None):
    """Проверка брони, созданной через подбор. Вызывать под блокировкой записи."""
    if not (item.table_id and item.visit_date and item.visit_time):
        return "Укажите стол, дату и время для проверки свободного интервала."
    if item.visit_date.year < 2 or item.visit_date.year >= 9999:
        return "Укажите корректную дату посещения."
    if not item.table.is_active or not item.table.is_bookable:
        return "Выбранный стол недоступен."
    if item.table.seats is not None and item.table.seats < item.guests:
        return "Количество гостей превышает вместимость выбранного стола."
    conflicts = table_conflicts(item)
    if conflicts:
        if any(c.unknown_time and c.request.visit_date > item.visit_date for c in conflicts):
            return "В следующей смене на этом столе есть бронь без времени. Уточните интервал."
        return conflict_message(item, conflicts) + " Выберите другой интервал или стол."
    start, end = booking_interval(item)
    local_now = timezone.localtime(now) if now else timezone.localtime()
    if item.visit_date == business_date(local_now):
        current = local_now.replace(tzinfo=None)
        active = (GuestRequest.objects.filter(Q(table_id=item.table_id) | Q(extra_tables=item.table_id),
                                               visit_date=item.visit_date, shift_state__in=["seated", "bill"])
                  .exclude(status__in=CLOSED).exclude(pk=item.pk).distinct())
        for other in active:
            interval = booking_interval(other)
            if not interval or interval[1] <= current:
                if end > current:
                    return "Стол фактически занят, время освобождения не подтверждено."
            elif start < interval[1] and end > min(interval[0], current):
                return "Стол фактически занят. Выберите другой интервал или стол."
    return None
