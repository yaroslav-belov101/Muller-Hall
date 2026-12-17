from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models, transaction

from .customer_key import customer_key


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
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Карточка гостя"
        verbose_name_plural = "Карточки гостей"
        ordering = ["-updated_at", "pk"]

    def __str__(self):
        return f"Гость №{self.pk}"


class GuestRequest(models.Model):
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

    customer = models.ForeignKey(Customer, null=True, blank=True, editable=False,
                                 on_delete=models.SET_NULL, related_name="visits")
    service = models.CharField("Услуга", max_length=20, choices=Service.choices)
    name = models.CharField("Имя гостя", max_length=120)
    phone = models.CharField("Телефон", max_length=32)
    visit_date = models.DateField("Дата посещения", null=True, blank=True)
    visit_time = models.TimeField("Время", null=True, blank=True)
    guests = models.PositiveSmallIntegerField("Количество гостей", default=1)
    duration_minutes = models.PositiveSmallIntegerField("Продолжительность", null=True, blank=True, choices=DURATION_CHOICES)
    event_type = models.CharField("Повод", max_length=80, blank=True)
    comment = models.TextField("Комментарий гостя", blank=True)
    staff_note = models.TextField("Внутренняя заметка", blank=True, help_text="Видна только сотрудникам.")
    status = models.CharField("Статус", max_length=20, choices=Status.choices, default=Status.NEW)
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
        if fields is not None and not {"phone", "is_walkin", "customer", "customer_id"}.intersection(fields):
            return super().save(*args, **kwargs)
        with transaction.atomic():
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
    weight = models.CharField("Выход / объём", max_length=80, blank=True)
    price = models.DecimalField("Цена, ₽", max_digits=9, decimal_places=2, null=True, blank=True,
                                validators=[MinValueValidator(Decimal("0.01"))])
    vegan = models.BooleanField("VEGAN", default=False)
    position = models.PositiveIntegerField("Порядок", default=100)
    is_visible = models.BooleanField("Показывать на сайте", default=True)
    is_stopped = models.BooleanField("В стоп-листе", default=False)
    # Отдельная таблица для изображения: список блюд не загружает бинарные данные.
    photo_hash = models.CharField(max_length=64, blank=True, default="", editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "pk"]
        verbose_name = "Блюдо"
        verbose_name_plural = "Блюда"
        permissions = [("set_menu_stoplist", "Может управлять стоп-листом")]
        constraints = [models.CheckConstraint(condition=models.Q(price__isnull=True) | models.Q(price__gt=0),
                                              name="menu_price_positive")]

    def __str__(self):
        return self.name

    @property
    def published(self):
        return self.is_visible and self.section.is_visible and self.section.group.is_visible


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

    class Meta:
        constraints = [models.UniqueConstraint(fields=['month', 'service', 'status', 'is_walkin'], name='archive_month_bucket_unique')]
