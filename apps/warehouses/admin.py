from django.contrib import admin

from apps.common.admin import ProtectedMasterAdmin

from .models import Warehouse, WarehouseLocation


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
