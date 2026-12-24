from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.db.models.functions import Length

from .models import GuestRequest, HallTable
from .roles import CHIEF, ADMIN

MAX_GUESTS = 300


class _GuestsValidationMixin:
    def clean_visit_date(self):
        day = self.cleaned_data.get("visit_date")
        if day and not 2 <= day.year <= 9998:
            raise forms.ValidationError("Укажите корректную дату посещения.")
        return day

    def clean_guests(self):
        guests = self.cleaned_data.get("guests")
        if guests is None or guests < 1 or guests > MAX_GUESTS:
            raise forms.ValidationError(f"Количество гостей: от 1 до {MAX_GUESTS}.")
        return guests


def _staff_choices(form):
    """В «Ответственных» — только активные сотрудники (плюс уже назначенный, если он стал неактивным)."""
    field = form.fields["assigned_to"]
    condition = Q(is_staff=True, is_active=True) & (Q(is_superuser=True) | Q(groups__name__in=[CHIEF, ADMIN]))
    if form.instance and form.instance.assigned_to_id:
        condition |= Q(pk=form.instance.assigned_to_id)
    field.queryset = get_user_model().objects.filter(condition).distinct().order_by("first_name", "username")
    field.empty_label = "Не назначен"
    field.label_from_instance = lambda user: user.get_full_name() or user.get_username()


def _table_choices(form):
    """Стол/зона для брони: только активные столы и зоны (плюс уже выбранный, если его скрыли)."""
    field = form.fields["table"]
    condition = Q(is_active=True, kind__in=[HallTable.Kind.TABLE, HallTable.Kind.ZONE])
    if form.instance and form.instance.table_id:
        condition |= Q(pk=form.instance.table_id)
    field.queryset = HallTable.objects.filter(condition).order_by(Length("label"), "label")
    field.label_from_instance = lambda t: f"{t.label} · {t.seats} мест" if t.seats else t.label
    field.empty_label = "Не выбран"


PUBLIC_SERVICES = (
    GuestRequest.Service.TABLE, GuestRequest.Service.BOWLING,
    GuestRequest.Service.BILLIARDS, GuestRequest.Service.BANQUET,
)


class PublicRequestForm(_GuestsValidationMixin, forms.ModelForm):
    """Форма публичного сайта: только поля, которые вправе заполнять гость."""

    class Meta:
        model = GuestRequest
        fields = [
            "service", "name", "phone", "visit_date", "visit_time", "guests",
            "duration_minutes", "event_type", "comment",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Гость выбирает только из услуг сайта; «Другое» ставят сотрудники.
        self.fields["service"].choices = [c for c in GuestRequest.Service.choices if c[0] in PUBLIC_SERVICES]


class GuestRequestForm(_GuestsValidationMixin, forms.ModelForm):
    class Meta:
        model = GuestRequest
        fields = [
            "service", "name", "phone", "visit_date", "visit_time", "guests",
            "duration_minutes", "event_type", "table", "comment", "staff_note", "assigned_to",
        ]
        widgets = {
            "visit_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "visit_time": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
            "comment": forms.Textarea(attrs={"rows": 3}),
            "staff_note": forms.Textarea(attrs={"rows": 4, "placeholder": "Например: гость просит столик у окна."}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["staff_note"].help_text = "Внутренняя заметка. Гость её не видит."
        self.fields["duration_minutes"].choices = [("", "Не указана")] + list(GuestRequest._meta.get_field("duration_minutes").choices)
        self.fields["duration_minutes"].help_text = "Нужна для проверки пересечений по столам. Если не указана, считаем 2 часа."
        if self.instance.pk and self.instance.is_walkin:
            self.fields["phone"].required = False  # у гостей без брони телефона нет
        _staff_choices(self)
        _table_choices(self)


class StatusForm(forms.ModelForm):
    class Meta:
        model = GuestRequest
        fields = ["status", "assigned_to"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _staff_choices(self)


class HallTableForm(forms.ModelForm):
    """Проверка строки схемы зала при сохранении из редактора."""

    class Meta:
        model = HallTable
        fields = ["label", "kind", "shape", "x", "y", "w", "h", "seats", "note", "is_active", "online_service"]

    def clean_label(self):
        label = self.cleaned_data["label"].strip()
        if not label:
            raise forms.ValidationError("Укажите номер или название.")
        return label

    def clean(self):
        data = super().clean()
        if self.instance.pk and (not data.get("is_active") or data.get("kind") not in (HallTable.Kind.TABLE, HallTable.Kind.ZONE)):
            from .models import ServiceOrder
            if ServiceOrder.objects.filter(state="open").filter(Q(visit__table_id=self.instance.pk) | Q(visit__extra_tables__pk=self.instance.pk)).exists():
                self.add_error(None, "Сначала закройте внутренний заказ перед скрытием объекта или изменением его типа.")
        if data.get("online_service") and data.get("kind") not in (HallTable.Kind.TABLE, HallTable.Kind.ZONE):
            self.add_error("online_service", "Онлайн-подбор доступен только для столов и зон.")
        x, y, w, h = (data.get(key) for key in ("x", "y", "w", "h"))
        if None in (x, y, w, h):
            return data
        if not (20 <= w <= 600 and 20 <= h <= 600):
            raise forms.ValidationError("Размер объекта: от 20 до 600 единиц.")
        if x + w > HallTable.PLAN_WIDTH or y + h > HallTable.PLAN_HEIGHT:
            raise forms.ValidationError("Объект выходит за границы схемы.")
        seats = data.get("seats")
        if seats is not None and not 1 <= seats <= 500:
            raise forms.ValidationError("Количество мест: от 1 до 500.")
        return data
