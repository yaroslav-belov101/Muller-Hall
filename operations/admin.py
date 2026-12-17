from django.contrib import admin
from .models import ChangeLog, GuestRequest, HallTable
from .occupancy import sync_occupancy


@admin.register(GuestRequest)
class GuestRequestAdmin(admin.ModelAdmin):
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
class HallTableAdmin(admin.ModelAdmin):
    """Запасной способ правки схемы. Основной — редактор на странице «Схема зала»."""
    list_display = ("label", "kind", "shape", "seats", "online_service", "is_active")
    list_filter = ("kind", "online_service", "is_active")
    search_fields = ("label", "note")
