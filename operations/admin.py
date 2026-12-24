from django.contrib import admin
from django import forms
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from .service_orders import has_open_order, LIVE_STATUSES
from .models import ServiceOrder
from .forms import HallTableForm
from .models import ChangeLog, GuestRequest, HallTable
from .occupancy import sync_occupancy
from .db_transactions import operational_write


class OperationalAdmin(admin.ModelAdmin):
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if request.method == "POST":
            with operational_write():
                return super().changeform_view(request, object_id, form_url, extra_context)
        return super().changeform_view(request, object_id, form_url, extra_context)

    def delete_view(self, request, object_id, extra_context=None):
        if request.method == "POST":
            with operational_write():
                return super().delete_view(request, object_id, extra_context)
        return super().delete_view(request, object_id, extra_context)

    def delete_queryset(self, request, queryset):
        with operational_write():
            return super().delete_queryset(request, queryset)


class GuestRequestAdminForm(forms.ModelForm):
    class Meta:
        model = GuestRequest
        fields = "__all__"

    def clean(self):
        data = super().clean()
        if self.instance.pk and has_open_order(self.instance.pk):
            blocked = {"table","extra_tables","visit_date","visit_time","guests","service","duration_minutes","is_walkin"}
            if (set(self.changed_data) & blocked
                    or ("status" in self.changed_data and data.get("status") not in LIVE_STATUSES)
                    or ("shift_state" in self.changed_data and data.get("shift_state") not in ("seated","bill"))):
                raise forms.ValidationError("Сначала закройте внутренний заказ.")
        return data


@admin.register(GuestRequest)
class GuestRequestAdmin(OperationalAdmin):
    form = GuestRequestAdminForm

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request,obj) and (obj is None or not has_open_order(obj.pk))

    def delete_queryset(self, request, queryset):
        with operational_write():
            if queryset.filter(service_order__state="open").exists():
                raise PermissionDenied("Нельзя удалить визит с открытым заказом.")
            return super().delete_queryset(request,queryset)
    list_display = ("id", "name", "phone", "service", "visit_date", "visit_time", "guests", "table", "status", "assigned_to", "created_at")
    list_filter = ("status", "service", "is_walkin", "visit_date")
    search_fields = ("name", "phone", "comment", "staff_note", "table__label")
    autocomplete_fields = ("assigned_to", "table", "extra_tables")
    readonly_fields = ("consent_at", "created_at", "updated_at")
    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        sync_occupancy(form.instance)

    date_hierarchy = "visit_date"
    ordering = ("-visit_date", "-visit_time", "-created_at")
    fieldsets = (
        ("Бронь и гость", {"fields": ("service", "name", "phone", "visit_date", "visit_time", "guests", "duration_minutes", "event_type")}),
        ("Рассадка", {"fields": ("table", "extra_tables", "shift_state")}),
        ("Статус и ответственный", {"fields": ("status", "assigned_to", "is_walkin")}),
        ("Комментарии", {"fields": ("comment", "staff_note")}),
        ("Системная информация", {"fields": ("consent_at", "created_at", "updated_at"), "classes": ("collapse",)}),
    )


@admin.register(ChangeLog)
class ChangeLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "actor", "action", "summary", "request", "ip_address")
    list_filter = ("action", "created_at")
    search_fields = ("summary", "actor__username", "request__name", "request__phone")
    readonly_fields = ("request", "actor", "action", "summary", "changes", "ip_address", "created_at")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(HallTable)
class HallTableAdmin(OperationalAdmin):
    """Запасной способ правки схемы. Основной — редактор на странице «Схема зала»."""
    form = HallTableForm
    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request,obj) and (obj is None or not ServiceOrder.objects.filter(state="open").filter(Q(visit__table=obj)|Q(visit__extra_tables=obj)).exists())

    def delete_queryset(self, request, queryset):
        with operational_write():
            if ServiceOrder.objects.filter(state="open").filter(Q(visit__table__in=queryset)|Q(visit__extra_tables__in=queryset)).exists():
                raise PermissionDenied("Нельзя удалить объект с открытым заказом.")
            return super().delete_queryset(request,queryset)

    list_display = ("label", "kind", "shape", "seats", "online_service", "is_active")
    list_filter = ("kind", "online_service", "is_active")
    search_fields = ("label", "note")
