from uuid import uuid4
from .db_transactions import operational_write
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models

from .customer_key import customer_key
from .crm_normalization import search_name, search_phone


def format_duration(minutes):
    """30 -> «30 мин», 120 -> «2 часа», 90 -> «1 ч 30 мин»."""
    if not minutes:
        return ""
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{rest} мин"
    if rest:
        return f"{hours} ч {rest} мин"
    word = "часов" if 11 <= hours % 100 <= 14 else {1: "час", 2: "часа", 3: "часа", 4: "часа"}.get(hours % 10, "часов")
    return f"{hours} {word}"


DURATION_CHOICES = [(m, format_duration(m)) for m in range(30, 8 * 60 + 1, 30)]


class GuestRequestQuerySet(models.QuerySet):
    def regular(self):
        """Заявки гостей без «гостей без брони» (их сажает персонал в зале, они не относятся к обращениям с сайта)."""
        return self.filter(is_walkin=False)


class HallTable(models.Model):
    """Объект на схеме зала: стол, зона (VIP, банкет), бар или служебное место.
    Координаты и размеры — в условных единицах плана 1000 × 700 (см. PLAN_WIDTH/PLAN_HEIGHT)."""

    PLAN_WIDTH = 1000
    PLAN_HEIGHT = 700

    class Kind(models.TextChoices):
        TABLE = "table", "Стол"
        ZONE = "zone", "Зона"
        BAR = "bar", "Бар"
        SERVICE = "service", "Служебное"

    class Shape(models.TextChoices):
        RECT = "rect", "Прямоугольник"
        DIAMOND = "diamond", "Ромб"
        CIRCLE = "circle", "Круг"

    class OnlineService(models.TextChoices):
        TABLE = "table", "Ресторан"
        BOWLING = "bowling", "Боулинг"
        BILLIARDS = "billiards", "Бильярд"

    label = models.CharField("Номер / название", max_length=40, unique=True)
    kind = models.CharField("Тип", max_length=10, choices=Kind.choices, default=Kind.TABLE)
    shape = models.CharField("Форма", max_length=10, choices=Shape.choices, default=Shape.RECT)
    x = models.PositiveSmallIntegerField("X", default=0)
    y = models.PositiveSmallIntegerField("Y", default=0)
    w = models.PositiveSmallIntegerField("Ширина", default=80)
    h = models.PositiveSmallIntegerField("Высота", default=80)
    seats = models.PositiveSmallIntegerField("Мест", null=True, blank=True)
    online_service = models.CharField("Услуга онлайн-подбора", max_length=20, choices=OnlineService.choices,
                                      blank=True, default="", help_text="Пустое значение — не участвует в онлайн-подборе.")
    note = models.CharField("Заметка", max_length=120, blank=True)
    is_active = models.BooleanField("Показывать на схеме", default=True)

    class Meta:
        ordering = ["id"]
        verbose_name = "Стол зала"
        verbose_name_plural = "Схема зала"

    def __str__(self):
        return self.label

    @property
    def is_bookable(self):
        return self.kind in (self.Kind.TABLE, self.Kind.ZONE)


class Customer(models.Model):
    """Карточка по контактному номеру. Имя и телефон берутся из связанных заявок."""
    key = models.CharField(max_length=64, unique=True, editable=False)
    note = models.TextField("Предпочтения гостя", max_length=1500, blank=True)
    favorite = models.BooleanField("Постоянный гость (отметка сотрудника)", default=False)
    class Seating(models.TextChoices):
        WINDOW = "window", "У окна"
        QUIET = "quiet", "В тихой части зала"
        CENTER = "center", "В центральной части зала"

    preferred_seating = models.CharField("Предпочтение по размещению", max_length=12, choices=Seating.choices, blank=True, default="")
    preferred_service = models.CharField("Предпочитаемая услуга", max_length=20, choices=[
        ("table", "Столик"), ("bowling", "Боулинг"), ("billiards", "Бильярд"),
        ("banquet", "Банкет"), ("other", "Другое"),
    ], blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Карточка гостя"
        verbose_name_plural = "Карточки гостей"
        ordering = ["-updated_at", "pk"]

    def __str__(self):
        return f"Гость №{self.pk}"


class GuestRequest(models.Model):
    bundle = models.UUIDField(null=True, editable=False, db_index=True)
    DEFAULT_DURATION = 120  # минут: для проверки пересечений, если продолжительность не указана

    class Service(models.TextChoices):
        TABLE = "table", "Столик"
        BOWLING = "bowling", "Боулинг"
        BILLIARDS = "billiards", "Бильярд"
        BANQUET = "banquet", "Банкет"
        OTHER = "other", "Другое"

    class Status(models.TextChoices):
        NEW = "new", "Новая"
        CONFIRMED = "confirmed", "Подтверждена"
        IN_PROGRESS = "in_progress", "В работе"
        COMPLETED = "completed", "Завершена"
        CANCELLED = "cancelled", "Отменена"

    class CancellationReason(models.TextChoices):
        GUEST = "guest", "Отмена гостем по ссылке"
        STAFF = "staff", "Отмена сотрудником"
        NO_SHOW = "no_show", "Неявка, отмеченная сотрудником"

    customer = models.ForeignKey(Customer, null=True, blank=True, editable=False,
                                 on_delete=models.SET_NULL, related_name="visits")
    service = models.CharField("Услуга", max_length=20, choices=Service.choices)
    name = models.CharField("Имя гостя", max_length=120)
    phone = models.CharField("Телефон", max_length=32)
    # Search derivatives are deleted with the request; they are not exported or displayed.
    crm_name_search = models.CharField(max_length=480, blank=True, default="", editable=False, db_index=True)
    crm_phone_search = models.CharField(max_length=32, blank=True, default="", editable=False)
    visit_date = models.DateField("Дата посещения", null=True, blank=True)
    visit_time = models.TimeField("Время", null=True, blank=True)
    guests = models.PositiveSmallIntegerField("Количество гостей", default=1)
    duration_minutes = models.PositiveSmallIntegerField("Продолжительность", null=True, blank=True, choices=DURATION_CHOICES)
    event_type = models.CharField("Повод", max_length=80, blank=True)
    comment = models.TextField("Комментарий гостя", blank=True)
    staff_note = models.TextField("Внутренняя заметка", blank=True, help_text="Видна только сотрудникам.")
    status = models.CharField("Статус", max_length=20, choices=Status.choices, default=Status.NEW)
    cancellation_reason = models.CharField("Вид отмены", max_length=12, choices=CancellationReason.choices, blank=True, default="", editable=False)
    table = models.ForeignKey(
        HallTable, verbose_name="Стол / зона", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="requests",
    )
    extra_tables = models.ManyToManyField("HallTable", blank=True, related_name="extra_requests", verbose_name="Доп. столы")
    shift_state = models.CharField("Состояние в зале", max_length=10, blank=True, choices=[("seated", "Гости за столом"), ("bill", "Счёт")])
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="Ответственный", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="guest_requests"
    )
    is_walkin = models.BooleanField("Гость без брони", default=False, help_text="Посажен в зале сотрудником; не попадает в списки заявок, счётчики и CSV.")
    consent_at = models.DateTimeField("Согласие на обработку ПДн", null=True, blank=True)
    reminder_email = models.EmailField("Email для напоминаний", blank=True, default="")
    created_at = models.DateTimeField("Создана", auto_now_add=True)
    updated_at = models.DateTimeField("Обновлена", auto_now=True)

    objects = GuestRequestQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Заявка"
        verbose_name_plural = "Заявки"
        permissions = [
            ("export_guestrequest", "Может выгружать заявки в CSV"),
            ("serve_hall", "Может обслуживать столы текущей смены"),
            ("manage_staff", "Может управлять сотрудниками"),
            ("view_analytics", "Может просматривать аналитику заведения"),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(cancellation_reason="") |
                models.Q(status="cancelled", is_walkin=False, cancellation_reason__in=("guest", "staff", "no_show")),
                name="request_cancel_reason_valid"),
        ]
        indexes = [
            models.Index(fields=["visit_date", "status"], name="req_visit_status_idx"),
            models.Index(fields=["status", "created_at"], name="req_status_created_idx"),
            models.Index(fields=["created_at"], name="req_created_idx"),
            models.Index(fields=["table", "visit_date"], name="req_table_visit_idx"),
        ]

    def __str__(self):
        return f"#{self.pk} · {self.get_service_display()} · {self.name}"

    def save(self, *args, **kwargs):
        # Частичные обновления статуса не перечитывают и не изменяют контакт.
        fields = kwargs.get("update_fields")
        if fields is None or {"name", "is_walkin"}.intersection(fields):
            self.crm_name_search = "" if self.is_walkin else search_name(self.name)
            if fields is not None:
                fields = set(fields) | {"crm_name_search"}
        if fields is None or {"phone", "is_walkin"}.intersection(fields):
            self.crm_phone_search = "" if self.is_walkin else search_phone(self.phone)
            if fields is not None:
                fields = set(fields) | {"crm_phone_search"}
        if fields is not None:
            kwargs["update_fields"] = fields
        # A reopened or walk-in record must not inherit a previous no-show disposition.
        if (fields is None or {"status", "is_walkin"}.intersection(fields)) and (self.status != self.Status.CANCELLED or self.is_walkin):
            self.cancellation_reason = ""
            if fields is not None:
                fields = set(fields) | {"cancellation_reason"}
                kwargs["update_fields"] = fields
        if fields is not None and not {"phone", "is_walkin", "customer", "customer_id"}.intersection(fields):
            return super().save(*args, **kwargs)
        with operational_write():
            old = type(self).objects.filter(pk=self.pk).values_list("customer_id", flat=True).first() if self.pk else None
            key = "" if self.is_walkin else customer_key(self.phone)
            self.customer = Customer.objects.get_or_create(key=key)[0] if key else None
            if fields is not None:
                kwargs["update_fields"] = set(fields) | {"customer"}
            result = super().save(*args, **kwargs)
            if old and old != self.customer_id and not type(self).objects.filter(customer_id=old).exists():
                Customer.objects.filter(pk=old).delete()
            return result

    @property
    def effective_duration(self):
        return self.duration_minutes or self.DEFAULT_DURATION

    @property
    def duration_label(self):
        return format_duration(self.duration_minutes)


class PublicSubmission(models.Model):
    """Retry receipt, removed together with the original guest request."""
    key = models.UUIDField(primary_key=True, editable=False)
    request = models.OneToOneField(GuestRequest, on_delete=models.CASCADE, related_name="submission")
    fingerprint = models.CharField(max_length=64, editable=False)
    availability = models.CharField(max_length=16, null=True, editable=False)

class ChangeLog(models.Model):
    class Action(models.TextChoices):
        CREATED = "created", "Создание"
        UPDATED = "updated", "Изменение"
        STATUS = "status", "Смена статуса"
        ASSIGNED = "assigned", "Назначение сотрудника"

    request = models.ForeignKey(
        GuestRequest, verbose_name="Заявка", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="change_logs"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="Сотрудник", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="muller_change_logs"
    )
    action = models.CharField("Действие", max_length=20, choices=Action.choices)
    summary = models.CharField("Описание", max_length=255)
    changes = models.JSONField("Изменения", default=dict, blank=True)
    ip_address = models.GenericIPAddressField("IP-адрес", null=True, blank=True)
    created_at = models.DateTimeField("Дата и время", auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Запись журнала"
        verbose_name_plural = "Журнал изменений"
        indexes = [models.Index(fields=["created_at"], name="log_created_idx")]

    def __str__(self):
        return f"{self.created_at:%d.%m.%Y %H:%M} · {self.summary}"


# Меню ресторана. Якоря опубликованных категорий остаются стабильными при переименовании.
def menu_anchor():
    from uuid import uuid4
    return "menu-" + uuid4().hex


def section_anchor():
    from uuid import uuid4
    return "section-" + uuid4().hex


class MenuGroup(models.Model):
    title = models.CharField("Название раздела", max_length=120)
    anchor = models.SlugField(max_length=60, unique=True, default=menu_anchor, editable=False)
    subtitle = models.CharField("Подзаголовок", max_length=300, blank=True)
    position = models.PositiveIntegerField("Порядок", default=100)
    is_visible = models.BooleanField("Показывать на сайте", default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "pk"]
        verbose_name = "Раздел меню"
        verbose_name_plural = "Разделы меню"

    def __str__(self):
        return self.title


class MenuSection(models.Model):
    group = models.ForeignKey(MenuGroup, on_delete=models.PROTECT, related_name="sections", verbose_name="Раздел")
    title = models.CharField("Название категории", max_length=120)
    anchor = models.SlugField(max_length=60, unique=True, default=section_anchor, editable=False)
    note = models.CharField("Примечание", max_length=300, blank=True)
    position = models.PositiveIntegerField("Порядок", default=100)
    is_visible = models.BooleanField("Показывать на сайте", default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "pk"]
        verbose_name = "Категория меню"
        verbose_name_plural = "Категории меню"

    def __str__(self):
        return f"{self.group.title} / {self.title}"


class MenuItem(models.Model):
    section = models.ForeignKey(MenuSection, on_delete=models.PROTECT, related_name="items", verbose_name="Категория")
    name = models.CharField("Название блюда", max_length=180)
    description = models.TextField("Состав / описание", max_length=1500, blank=True)
    nutrition = models.CharField("КБЖУ на порцию", max_length=160, blank=True)
    allergens = models.CharField("Аллергены", max_length=300, blank=True)
    weight = models.CharField("Выход / объём", max_length=80, blank=True)
    price = models.DecimalField("Цена, ₽", max_digits=9, decimal_places=2, null=True, blank=True,
                                validators=[MinValueValidator(Decimal("0.01"))])
    vegan = models.BooleanField("VEGAN", default=False)
    position = models.PositiveIntegerField("Порядок", default=100)
    is_visible = models.BooleanField("Показывать на сайте", default=True)
    is_stopped = models.BooleanField("В стоп-листе", default=False)
    # None means no stock tracking; zero is a known empty balance, not unknown.
    stock_quantity = models.PositiveIntegerField("Остаток, порций", null=True, blank=True,
        validators=[MaxValueValidator(1000000)], default=None)
    stock_threshold = models.PositiveIntegerField("Порог малого остатка", null=True, blank=True,
        validators=[MaxValueValidator(1000000)], default=None)
    # Отдельная таблица для изображения: список блюд не загружает бинарные данные.
    photo_hash = models.CharField(max_length=64, blank=True, default="", editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "pk"]
        verbose_name = "Блюдо"
        verbose_name_plural = "Блюда"
        permissions = [
            ("set_menu_stoplist", "Может управлять стоп-листом"),
            ("manage_menu_stock", "Может учитывать движение порций"),
            ("configure_menu_stock", "Может настраивать учёт порций"),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(price__isnull=True) | models.Q(price__gt=0), name="menu_price_positive"),
            models.CheckConstraint(condition=(
                models.Q(stock_quantity__isnull=True, stock_threshold__isnull=True) |
                models.Q(stock_quantity__isnull=False, stock_threshold__isnull=False,
                         stock_quantity__gte=0, stock_quantity__lte=1000000,
                         stock_threshold__gte=0, stock_threshold__lte=1000000)),
                name="menu_stock_pair_valid"),
        ]

    def __str__(self):
        return self.name

    @property
    def published(self):
        return self.is_visible and self.section.is_visible and self.section.group.is_visible

    @property
    def effective_stopped(self):
        return self.is_stopped or self.stock_quantity == 0

    @property
    def stock_state(self):
        if self.stock_quantity is None:
            return "untracked"
        if self.stock_quantity == 0:
            return "empty"
        if self.stock_quantity <= self.stock_threshold:
            return "low"
        return "ok"

    @property
    def menu_state(self):
        return "hidden" if not self.published else "stopped" if self.effective_stopped else "available"


class MenuItemEvent(models.Model):
    """Operational history, retained when a catalog position is deleted."""
    class Kind(models.TextChoices):
        PRICE = "price", "Цена"
        STOCK = "stock", "Остаток"
        STOP = "stop", "Ручной стоп"
        VISIBILITY = "visibility", "Публикация позиции"
        CATEGORY = "category", "Категория"

    class Action(models.TextChoices):
        PRICE = "price", "Изменение цены"
        ENABLE = "enable", "Начало учёта"
        THRESHOLD = "threshold", "Изменение порога"
        DISABLE = "disable", "Отключение учёта"
        RECEIVE = "receive", "Пополнение"
        CONSUME = "consume", "Списание"
        ORDER_SEND = "order_send", "Списание по заказу"
        COUNT = "count", "Инвентаризация"
        STOP = "stop", "В ручной стоп"
        RESUME = "resume", "Снят ручной стоп"
        HIDE = "hide", "Скрыта позиция"
        SHOW = "show", "Позиция показана"
        MOVE = "move", "Перенос категории"

    item = models.ForeignKey(MenuItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="operations_history")
    item_ref = models.PositiveBigIntegerField(editable=False)
    item_name = models.CharField(max_length=180)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    action = models.CharField(max_length=12, choices=Action.choices)
    before_value = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    after_value = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["item_ref", "-created_at"], name="menu_event_item_time_idx"),
                   models.Index(fields=["kind", "-created_at"], name="menu_event_kind_time_idx")]
        verbose_name = "Операция меню"
        verbose_name_plural = "История операций меню"


class ServiceOrder(models.Model):
    """One non-fiscal ticket per seated visit. No guest names or payment data."""
    class State(models.TextChoices):
        OPEN = "open", "Открыт"
        CLOSED = "closed", "Завершён"
        VOID = "void", "Отменён"

    visit = models.OneToOneField(GuestRequest, null=True, blank=True, on_delete=models.SET_NULL, related_name="service_order")
    table_label = models.CharField(max_length=240)
    business_day = models.DateField()
    guest_count = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(300)])
    state = models.CharField(max_length=10, choices=State.choices, default=State.OPEN)
    revision = models.PositiveIntegerField(default=1)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        permissions = [
            ("manage_serviceorder", "Может оформлять внутренние заказы"),
            ("prepare_serviceorder", "Может работать с очередью приготовления"),
        ]
        indexes = [models.Index(fields=["state", "business_day"], name="service_order_state_day_idx")]
        constraints = [
            models.CheckConstraint(condition=models.Q(guest_count__gte=1, guest_count__lte=300, revision__gte=1), name="service_order_bounds"),
            models.CheckConstraint(condition=(models.Q(state="open", closed_at__isnull=True, visit__isnull=False) |
                models.Q(state__in=("closed", "void"), closed_at__isnull=False)), name="service_order_state_valid"),
        ]
        verbose_name = "Внутренний заказ"
        verbose_name_plural = "Внутренние заказы"


class ServiceOrderLine(models.Model):
    kitchen_note = models.CharField(max_length=300, blank=True)
    class State(models.TextChoices):
        DRAFT = "draft", "Черновик"
        QUEUED = "queued", "В очереди"
        PREPARING = "preparing", "Готовится"
        READY = "ready", "Готово"
        SERVED = "served", "Подано"
        VOID = "void", "Отменено"

    order = models.ForeignKey(ServiceOrder, on_delete=models.CASCADE, related_name="lines")
    menu_item = models.ForeignKey(MenuItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    menu_item_ref = models.PositiveBigIntegerField()
    item_name = models.CharField(max_length=180)
    unit_price = models.DecimalField(max_digits=9, decimal_places=2)
    quantity = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(99)])
    guest_no = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(300)])
    state = models.CharField(max_length=12, choices=State.choices, default=State.DRAFT)
    stock_debited = models.BooleanField(default=False)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["pk"]
        indexes = [models.Index(fields=["state", "sent_at"], name="service_line_queue_idx")]
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gte=1, quantity__lte=99, guest_no__lte=300, unit_price__gt=0), name="service_line_bounds"),
            models.CheckConstraint(condition=(models.Q(state="draft", sent_at__isnull=True, stock_debited=False) |
                models.Q(state__in=("queued", "preparing", "ready", "served"), sent_at__isnull=False) |
                models.Q(state="void")), name="service_line_state_valid"),
            models.CheckConstraint(condition=models.Q(stock_debited=False) | models.Q(sent_at__isnull=False), name="service_line_debit_valid"),
        ]

    @property
    def subtotal(self):
        return self.unit_price * self.quantity


class ServiceOrderEvent(models.Model):
    order = models.ForeignKey(ServiceOrder, on_delete=models.CASCADE, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    line = models.ForeignKey(ServiceOrderLine, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    action = models.CharField(max_length=32)
    description = models.CharField(max_length=240)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["order", "-created_at"], name="service_event_order_idx")]



class MenuPhoto(models.Model):
    item = models.OneToOneField(MenuItem, on_delete=models.CASCADE, related_name="photo")
    data = models.BinaryField(editable=False)

    class Meta:
        verbose_name = "Фото блюда"
        verbose_name_plural = "Фото блюд"


class BookingNotice(models.Model):
    class Kind(models.TextChoices):
        NEW = "new", "Новая заявка"
        CANCEL = "cancel", "Гость отменил заявку"
        MOVE = "move", "Гость перенёс визит"

    request = models.ForeignKey(GuestRequest, related_name="notices", on_delete=models.CASCADE)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    read_by = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="read_booking_notices")

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "Уведомление о брони"
        verbose_name_plural = "Уведомления о бронях"
        constraints = [models.UniqueConstraint(fields=["request", "kind"], name="unique_booking_notice")]


class AnalyticsTracking(models.Model):
    """Начало записи фактических интервалов (создаётся миграцией v24)."""
    started_at = models.DateTimeField()

    class Meta:
        verbose_name = "Начало учёта загрузки"


class HallOccupancy(models.Model):
    """Интервал фактической занятости ресурса по действиям сотрудников."""
    request = models.ForeignKey(GuestRequest, on_delete=models.CASCADE, related_name="occupancy_intervals")
    table = models.ForeignKey(HallTable, on_delete=models.SET_NULL, null=True, related_name="occupancy_intervals")
    table_label = models.CharField(max_length=40)
    service = models.CharField(max_length=20, choices=GuestRequest.Service.choices)
    business_day = models.DateField()
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["started_at", "pk"]
        indexes = [models.Index(fields=["business_day", "service"], name="occupancy_day_service_idx")]
        constraints = [
            models.UniqueConstraint(fields=["request", "table"], condition=models.Q(ended_at__isnull=True),
                                    name="unique_open_hall_occupancy"),
            models.CheckConstraint(condition=models.Q(ended_at__isnull=True) | models.Q(ended_at__gte=models.F("started_at")),
                                   name="occupancy_nonnegative"),
        ]
        verbose_name = "Фактическая занятость"
        verbose_name_plural = "Фактическая занятость"


class StaffShift(models.Model):
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='work_shifts')
    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['employee'], condition=models.Q(ended_at__isnull=True), name='one_open_staff_shift')]


class PlannedShift(models.Model):
    """Planned staffing only. Never opens/closes a factual StaffShift."""
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="planned_shifts")
    position = models.CharField(max_length=32)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["starts_at", "pk"]
        indexes = [
            models.Index(fields=["employee", "starts_at", "ends_at"], name="planned_employee_interval_idx"),
            models.Index(fields=["starts_at", "ends_at"], name="planned_interval_idx"),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(ends_at__gt=models.F("starts_at")), name="planned_shift_positive"),
        ]
        verbose_name = "Плановая смена"
        verbose_name_plural = "Плановые смены"


class ShiftTable(models.Model):
    shift = models.ForeignKey(StaffShift, on_delete=models.CASCADE, related_name='assignments')
    table = models.ForeignKey(HallTable, on_delete=models.PROTECT)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['table'], condition=models.Q(active=True), name='one_active_table_assignment')]


def default_weekly_hours():
    return ['', '12:00-23:00', '12:00-23:00', '12:00-23:00', '12:00-02:00', '12:00-02:00', '12:00-23:00']


class VenueSettings(models.Model):
    weekly = models.JSONField(default=default_weekly_hours)
    online_enabled = models.BooleanField('Онлайн-бронирование', default=True)
    horizon = models.PositiveIntegerField('Горизонт бронирования (дней)', default=90, validators=[MinValueValidator(1), MaxValueValidator(365)])
    cancel_enabled = models.BooleanField('Самостоятельная отмена', default=True)
    cancel_minutes = models.PositiveIntegerField('Минимум минут до визита для отмены', default=0)
    notice_new = models.BooleanField('Уведомления о новых заявках', default=True)
    notice_cancel = models.BooleanField('Уведомления об отмене', default=True)
    email_enabled = models.BooleanField('Письма сотрудникам (при настроенном SMTP)', default=True)


class VenueException(models.Model):
    day = models.DateField('Дата', unique=True)
    hours = models.CharField('Часы работы', max_length=11, blank=True)
    reason = models.CharField('Причина', max_length=160, blank=True)
    closed_tables = models.ManyToManyField(HallTable, blank=True, verbose_name='Закрытые столы и зоны')


class ArchivedRequestTotal(models.Model):
    """Monthly totals of purged requests, without individual identifiers."""
    month = models.DateField()
    service = models.CharField(max_length=20)
    status = models.CharField(max_length=20)
    is_walkin = models.BooleanField(default=False)
    requests = models.PositiveBigIntegerField(default=0)
    guests = models.PositiveBigIntegerField(default=0)
    no_show_count = models.PositiveBigIntegerField(default=0)
    guest_cancel_count = models.PositiveBigIntegerField(default=0)
    staff_cancel_count = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['month', 'service', 'status', 'is_walkin'], name='archive_month_bucket_unique')]


class StaffNotice(models.Model):
    """Private, persistent operational notices, independent from guest booking notices."""
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="staff_notices")
    message = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["recipient", "read_at"], name="staffnotice_unread_idx")]
        verbose_name = "Уведомление сотрудника"
        verbose_name_plural = "Уведомления сотрудников"

class WaitlistEntry(models.Model):
    """A request for availability information, never a resource reservation."""
    class Status(models.TextChoices):
        WAITING = "waiting", "В ожидании"
        CONVERTED = "converted", "Заявка создана"
        CANCELLED = "cancelled", "Отменено"
        EXPIRED = "expired", "Время прошло"

    key = models.UUIDField(primary_key=True, editable=False)
    fingerprint = models.CharField(max_length=64, editable=False)
    service = models.CharField(max_length=20, choices=GuestRequest.Service.choices)
    visit_date = models.DateField()
    visit_time = models.TimeField()
    guests = models.PositiveSmallIntegerField()
    duration_minutes = models.PositiveSmallIntegerField(choices=DURATION_CHOICES)
    name = models.CharField(max_length=120, blank=True)
    phone = models.CharField(max_length=32, blank=True)
    comment = models.TextField(blank=True)
    email = models.EmailField(blank=True)
    consent_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    available_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.WAITING)
    booking = models.OneToOneField(GuestRequest, null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="waitlist_entry")
    mail_state = models.CharField(max_length=10, blank=True, default="")
    mail_claimed_at = models.DateTimeField(null=True, blank=True)
    mail_attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["created_at", "key"]
        indexes = [models.Index(fields=["status", "checked_at"], name="waitlist_scan_idx")]
        verbose_name = "Запись листа ожидания"
        verbose_name_plural = "Лист ожидания"


class VisitReminder(models.Model):
    """Claim a specific visit reminder before delivery; no email address or body stored twice."""
    request = models.ForeignKey(GuestRequest, on_delete=models.CASCADE, related_name="visit_reminders")
    visit_date = models.DateField()
    visit_time = models.TimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    state = models.CharField(max_length=10, default="sending")
    mail_claimed_at = models.DateTimeField(null=True, blank=True)
    mail_attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["request", "visit_date", "visit_time"],
                                                name="unique_visit_reminder")]


class StaffMFA(models.Model):
    """The TOTP seed is encrypted with a deployment key outside the database."""
    employee = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="staff_mfa")
    encrypted_secret = models.TextField()
    generation = models.UUIDField(default=uuid4, editable=False)
    last_counter = models.BigIntegerField(default=-1)
    enabled_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Двухфакторная аутентификация"


class StaffRecoveryCode(models.Model):
    profile = models.ForeignKey(StaffMFA, on_delete=models.CASCADE, related_name="recovery_codes")
    digest = models.CharField(max_length=64)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["profile", "digest"], name="unique_staff_recovery")]


class Member(models.Model):
    password_hash = models.CharField(max_length=128, blank=True)
    favorite_place = models.ForeignKey(HallTable, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="Любимый стол или зона")
    invited_by = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    # A verified address or number, never a staff credential or CRM lookup.
    identity = models.CharField(max_length=254, unique=True)
    name = models.CharField("Как к вам обращаться", max_length=80, blank=True)
    phone = models.CharField("Телефон для бронирования", max_length=32, blank=True)
    wishes = models.CharField("Пожелания к размещению", max_length=300, blank=True)
    birthday = models.DateField("Дата рождения", blank=True, null=True)
    avatar = models.BinaryField(blank=True, default=bytes)
    reminders = models.BooleanField("Получать напоминания о визитах по почте", default=False)
    favorites = models.ManyToManyField(MenuItem, blank=True)
    basket = models.JSONField(default=dict)
    joined = models.DateTimeField(auto_now_add=True)
    generation = models.PositiveIntegerField(default=1)
    subscription = models.JSONField(default=dict)


class MemberVisit(models.Model):
    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="visits")
    visit = models.OneToOneField(GuestRequest, on_delete=models.CASCADE, related_name="membership")
    score = models.PositiveSmallIntegerField(null=True)
    review = models.CharField(max_length=800, blank=True)
    notified = models.CharField(max_length=80, blank=True)


class MemberWait(models.Model):
    member = models.ForeignKey(Member, on_delete=models.CASCADE)
    entry = models.OneToOneField(WaitlistEntry, on_delete=models.CASCADE)


class GuestCall(models.Model):
    taken = models.DateTimeField(null=True)
    TYPES = (("waiter", "Позвать официанта"), ("bill", "Принести счёт"),
             ("late", "Опоздаю на 15 минут"), ("here", "Я на месте"), ("food", "Заказ из меню"), ("water","Принести воду"), ("cutlery","Приборы"), ("napkins","Салфетки"), ("extend","Продлить визит"), ("split","Разделить счёт"), ("other","Другая просьба"))
    visit = models.ForeignKey(GuestRequest, related_name="calls", on_delete=models.CASCADE)
    kind = models.CharField(max_length=12, choices=TYPES)
    items = models.JSONField(default=list)
    note = models.CharField(max_length=200, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    handled = models.DateTimeField(null=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    declined = models.BooleanField(default=False)


class ClubReceipt(models.Model):
    kopecks = models.PositiveSmallIntegerField(default=0)
    external_id = models.CharField(max_length=100, null=True, unique=True)
    gift = models.PositiveIntegerField(default=0)
    member = models.ForeignKey(Member, on_delete=models.CASCADE)
    link = models.OneToOneField(MemberVisit, null=True, on_delete=models.SET_NULL)
    paid = models.PositiveIntegerField()
    earned = models.PositiveIntegerField()
    spent = models.PositiveIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    created = models.DateTimeField(auto_now_add=True)


class ClubBonus(models.Model):
    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="bonuses")
    reason = models.CharField(max_length=80)
    points = models.PositiveIntegerField()
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["member", "reason"], name="one_club_bonus_per_event")]


class ClubRules(models.Model):
    gift_every = models.PositiveIntegerField(default=0)
    gift_points = models.PositiveIntegerField(default=0)
    points_enabled = models.BooleanField(default=False)
    cashback = models.PositiveSmallIntegerField(default=0)
    promos_enabled = models.BooleanField(default=True)
    offers_enabled = models.BooleanField(default=True)
    gifts_enabled = models.BooleanField(default=True)


class ClubGift(models.Model):
    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="gifts")
    title = models.CharField(max_length=140)
    expires = models.DateField()
    created = models.DateTimeField(auto_now_add=True)
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    used_at = models.DateTimeField(null=True)
    used_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")


class ClubPromo(models.Model):
    gift_title = models.CharField(max_length=140, blank=True)
    public = models.BooleanField(default=False)
    code = models.CharField(max_length=36, unique=True)
    points = models.PositiveIntegerField()
    expires = models.DateField()
    limit = models.PositiveIntegerField()
    active = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)


class PromoUse(models.Model):
    promo = models.ForeignKey(ClubPromo, on_delete=models.PROTECT, related_name="uses")
    member = models.ForeignKey(Member, on_delete=models.CASCADE)
    points = models.PositiveIntegerField()
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["promo", "member"], name="one_promo_per_member")]


class KeeperMatch(models.Model):
    """Retain the external order key even when the member removes the profile."""
    guid = models.UUIDField(unique=True)
    amount_minor = models.PositiveBigIntegerField()
    receipt = models.OneToOneField(ClubReceipt, null=True, on_delete=models.SET_NULL)
    created = models.DateTimeField(auto_now_add=True)


class GuestPortal(models.Model):
    headline = models.CharField(max_length=100, blank=True)
    disabled = models.JSONField(default=list)
    bowling = models.TextField(blank=True)
    billiards = models.TextField(blank=True)
    kids = models.TextField(blank=True)
    contact = models.CharField(max_length=120, blank=True)


class HallEvent(models.Model):
    title = models.CharField(max_length=100)
    description = models.TextField()
    starts = models.DateTimeField()
    capacity = models.PositiveIntegerField()
    published = models.BooleanField(default=True)
    attendees = models.ManyToManyField(Member, through="EventSeat")


class EventSeat(models.Model):
    event = models.ForeignKey(HallEvent, on_delete=models.CASCADE)
    member = models.ForeignKey(Member, on_delete=models.CASCADE)
    count = models.PositiveIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["event","member"],name="event_one_reservation")]


class GuestThread(models.Model):
    member = models.ForeignKey(Member, on_delete=models.CASCADE)
    topic = models.CharField(max_length=90)
    amount = models.PositiveIntegerField(default=0)
    balance = models.PositiveIntegerField(default=0)
    code = models.UUIDField(default=uuid4, unique=True)
    state = models.CharField(max_length=20, default="Новая")
    updated = models.DateTimeField(auto_now=True)


class GuestMessage(models.Model):
    thread = models.ForeignKey(GuestThread, on_delete=models.CASCADE, related_name="entries")
    text = models.TextField()
    created = models.DateTimeField(auto_now_add=True)
    staff = models.BooleanField(default=False)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)


class Evening(models.Model):
    owner = models.ForeignKey(Member, on_delete=models.CASCADE)
    title = models.CharField(max_length=80)
    token = models.UUIDField(default=uuid4, unique=True)
    plan = models.JSONField(default=list)
    people = models.PositiveIntegerField(default=2)


class Companion(models.Model):
    evening = models.ForeignKey(Evening, on_delete=models.CASCADE)
    member = models.ForeignKey(Member, on_delete=models.CASCADE)
    name = models.CharField(max_length=60)
    accepted = models.BooleanField(default=True)
    wishes = models.CharField(max_length=300, blank=True)
    basket = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["evening","member"],name="unique_companion")]


class GuestPreferences(models.Model):
    member = models.OneToOneField(Member, on_delete=models.CASCADE)
    theme = models.CharField(max_length=10, default="auto")
    large = models.BooleanField(default=False)
    reduced = models.BooleanField(default=False)
    avoid = models.CharField(max_length=180, blank=True)
    recent = models.JSONField(default=list)
    read = models.JSONField(default=list)


class GuestDevice(models.Model):
    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="devices")
    generation = models.PositiveIntegerField()
    label = models.CharField(max_length=90)
    created = models.DateTimeField(auto_now_add=True)
    expires = models.DateTimeField()
    revoked = models.BooleanField(default=False)


class DishRating(models.Model):
    member = models.ForeignKey(Member, on_delete=models.CASCADE)
    dish = models.ForeignKey(MenuItem, on_delete=models.CASCADE, related_name="guest_ratings")
    score = models.PositiveSmallIntegerField()
    comment = models.CharField(blank=True, max_length=400)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["member","dish"],name="one_dish_rating")]
