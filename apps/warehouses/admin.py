from django.contrib import admin

from apps.common.admin import ProtectedMasterAdmin

from .models import Warehouse, WarehouseLocation, WarehouseUserAccess


@admin.register(WarehouseUserAccess)
class WarehouseUserAccessAdmin(admin.ModelAdmin):
    list_display = ("user", "warehouse", "access_level", "is_active", "version", "updated_at")
    list_filter = ("access_level", "is_active", "warehouse")
    search_fields = ("user__username", "user__first_name", "user__last_name", "warehouse__code")
    readonly_fields = (
        "user",
        "warehouse",
        "access_level",
        "is_active",
        "version",
        "created_at",
        "updated_at",
        "created_by",
        "updated_by",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(Warehouse)
class WarehouseAdmin(ProtectedMasterAdmin):
    list_display = (
        "code",
        "name",
        "warehouse_kind",
        "responsible_user",
        "allows_commercial_reservations",
        "reservation_priority",
        "is_active",
    )
    list_filter = ("warehouse_kind", "allows_commercial_reservations", "is_active")
    search_fields = ("code", "name", "address")
    autocomplete_fields = ("responsible_user",)
    fieldsets = (
        (
            "Almacén",
            {
                "fields": (
                    "code",
                    "name",
                    "warehouse_kind",
                    "description",
                    "address",
                    "responsible_user",
                    "allows_commercial_reservations",
                    "reservation_priority",
                )
            },
        ),
        ("Control", {"fields": ("is_active",)}),
        ("Auditoría", {"fields": ("created_at", "updated_at", "created_by", "updated_by")}),
    )


@admin.register(WarehouseLocation)
class WarehouseLocationAdmin(ProtectedMasterAdmin):
    list_display = ("warehouse", "code", "name", "aisle", "rack", "shelf", "bin", "is_active")
    list_filter = ("warehouse", "is_active")
    search_fields = ("warehouse__code", "code", "name", "aisle", "rack", "shelf", "bin")
    autocomplete_fields = ("warehouse",)
    fieldsets = (
        (
            "Ubicación",
            {
                "fields": (
                    "warehouse",
                    "code",
                    "name",
                    "aisle",
                    "rack",
                    "shelf",
                    "bin",
                    "description",
                )
            },
        ),
        ("Control", {"fields": ("is_active",)}),
        ("Auditoría", {"fields": ("created_at", "updated_at", "created_by", "updated_by")}),
    )
