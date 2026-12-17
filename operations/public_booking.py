"""Доступность для гостей: без передачи схемы, идентификаторов столов и данных других гостей."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import re

from django.utils import timezone

from .booking import CLOSED, booking_interval, business_date, working_interval
from .models import DURATION_CHOICES, GuestRequest, HallTable, VenueException
from .venue import policy

ONLINE_SERVICES = {code for code, _ in HallTable.OnlineService.choices}
BOOKING_HORIZON = 90
SLOT_STEP = 30


@dataclass(frozen=True)
class Search:
    service: str
    day: date
    guests: int
    duration: int


def parse_search(service, day, guests, duration, now=None):
    """Общие ограничения публичного подбора и повторной проверки POST."""
    now = timezone.localtime(now) if now else timezone.localtime()
    if not isinstance(service, str) or service not in ONLINE_SERVICES:
        raise ValueError("Выберите услугу.")
    if not isinstance(day, date) or isinstance(day, datetime):
        if not isinstance(day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
            raise ValueError("Укажите дату посещения.")
        try:
            day = date.fromisoformat(day)
        except ValueError:
            raise ValueError("Укажите корректную дату посещения.") from None
    config = policy()
    if not config.online_enabled:
        raise ValueError("Онлайн-бронирование временно отключено.")
    today = business_date(now)
    if not today <= day <= today + timedelta(days=config.horizon):
        raise ValueError(f"Доступен подбор на ближайшие {config.horizon} дней.")
    if type(guests) not in (int, str) or not re.fullmatch(r"[0-9]{1,3}", str(guests)) or not 1 <= int(guests) <= 30:
        raise ValueError("Количество гостей: от 1 до 30. Для большой компании свяжитесь с администратором.")
    if type(duration) not in (int, str) or not re.fullmatch(r"[0-9]{1,3}", str(duration)) or int(duration) not in dict(DURATION_CHOICES):
        raise ValueError("Выберите продолжительность от 30 минут до 8 часов.")
    return Search(service, day, int(guests), int(duration))


def starts(search, now):
    """Начала получасовых интервалов в порядке рабочей смены, включая ночь пятницы/субботы."""
    shift = working_interval(search.day)
    if shift is None:
        return []
    opens, closes = shift
    current = now.replace(tzinfo=None, second=0, microsecond=0)
    result = []
    start = opens
    while start + timedelta(minutes=search.duration) <= closes:
        if start >= current:
            result.append(start)
        start += timedelta(minutes=SLOT_STEP)
    return result


def first_booking_day(now):
    today = business_date(now)
    for offset in range(policy().horizon + 1):
        day = today + timedelta(days=offset)
        if starts(Search("table", day, 2, 120), now):
            return day
    return today


def intersects(start, end, a, b):
    return start < b and a < end


class Availability:
    """Снимок расписания. При подтверждении выбора строится заново внутри транзакции."""

    def __init__(self, search, now=None, exclude_request_id=None):
        self.search = search
        self.now = timezone.localtime(now) if now else timezone.localtime()
        self.current = self.now.replace(tzinfo=None)
        self.tables = list(HallTable.objects.filter(is_active=True, online_service=search.service,
                           kind__in=[HallTable.Kind.TABLE, HallTable.Kind.ZONE]).order_by("pk"))
        closed = set(VenueException.objects.filter(day=search.day).values_list("closed_tables", flat=True))
        self.tables = [t for t in self.tables if t.pk not in closed]
        self.bookings = {t.pk: [] for t in self.tables}
        self.unassigned = []
        service_codes = {search.service, "other"}
        if search.service == "table":
            service_codes.add("banquet")
        if not self.tables:
            return
        requests = (GuestRequest.objects.filter(visit_date__range=(search.day - timedelta(days=1), search.day + timedelta(days=1)))
                    .exclude(status__in=CLOSED).prefetch_related("extra_tables"))
        if exclude_request_id is not None:
            requests = requests.exclude(pk=exclude_request_id)
        for item in requests:
            ids = {item.table_id, *(t.pk for t in item.extra_tables.all())} - {None}
            interval = booking_interval(item)
            live = item.visit_date == business_date(self.now) and item.shift_state in ("seated", "bill")
            record = (item.visit_date, interval, live)
            if not ids and item.service in service_codes:
                self.unassigned.append(record)
            for pk in ids & self.bookings.keys():
                self.bookings[pk].append(record)

    def state(self, record, start, end):
        day, interval, live = record
        if not interval:
            working_start = datetime.combine(day, time(4))
            working_end = working_start + timedelta(days=1)
            return "review" if intersects(start, end, working_start, working_end) else "free"
        a, b = interval
        if live:
            a = min(a, self.current)
            if b <= self.current:
                if start <= self.current < end:
                    return "busy"
                # Ожидать освобождения без подтверждения нельзя считать свободным.
                return "review" if end > self.current else "free"
        return "busy" if intersects(start, end, a, b) else "free"

    def candidate(self, start):
        """(публичный статус, подходящий ресурс или None). Идентификатор наружу не отдаётся."""
        end = start + timedelta(minutes=self.search.duration)
        if not self.tables:
            return "review", None
        free, uncertain = [], False
        for table in self.tables:
            states = [self.state(record, start, end) for record in self.bookings[table.pk]]
            if "busy" in states:
                continue
            if not table.seats or table.seats < self.search.guests or "review" in states:
                uncertain = True
                continue
            free.append(table)
        if free:
            # Нераспределённая заявка может потребовать одно из подходящих мест.
            if any(self.state(record, start, end) != "free" for record in self.unassigned):
                return "review", None
            return "available", min(free, key=lambda t: (t.seats, t.pk))
        return ("review", None) if uncertain else ("unavailable", None)

    def slots(self):
        return [{"time": start.strftime("%H:%M"), "next_day": start.date() != self.search.day,
                 "status": self.candidate(start)[0]} for start in starts(self.search, self.now)]

    def check_time(self, visit_time):
        for start in starts(self.search, self.now):
            if start.time() == visit_time:
                return self.candidate(start)
        raise ValueError("Выберите получасовой интервал в пределах рабочего времени.")
