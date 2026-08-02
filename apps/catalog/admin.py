from django.contrib import admin

from apps.common.admin import ProtectedMasterAdmin

from .models import Brand, Product, ProductCategory, UnitOfMeasure


@admin.register(ProductCategory)
class ProductCategoryAdmin(ProtectedMasterAdmin):
    list_display = ("code", "name", "parent", "is_active", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("code", "name")
    autocomplete_fields = ("parent",)
    fieldsets = (
        ("Identificación", {"fields": ("code", "name", "description", "parent")}),
        ("Control", {"fields": ("is_active",)}),
        ("Auditoría", {"fields": ("created_at", "updated_at", "created_by", "updated_by")}),
    )


@admin.register(Brand)
class BrandAdmin(ProtectedMasterAdmin):
    list_display = ("code", "name", "is_active", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("code", "name")
    fieldsets = (
        ("Identificación", {"fields": ("code", "name", "description")}),
        ("Control", {"fields": ("is_active",)}),
        ("Auditoría", {"fields": ("created_at", "updated_at", "created_by", "updated_by")}),
    )


@admin.register(UnitOfMeasure)
class UnitOfMeasureAdmin(ProtectedMasterAdmin):
    list_display = ("code", "name", "symbol", "allows_decimal", "is_active")
    list_filter = ("allows_decimal", "is_active")
    search_fields = ("code", "name", "symbol")
    fieldsets = (
        ("Identificación", {"fields": ("code", "name", "symbol", "description")}),
        ("Configuración", {"fields": ("allows_decimal",)}),
        ("Control", {"fields": ("is_active",)}),
        ("Auditoría", {"fields": ("created_at", "updated_at", "created_by", "updated_by")}),
    )


@admin.register(Product)
class ProductAdmin(ProtectedMasterAdmin):
    list_display = (
        "code",
        "name",
        "product_type",
        "category",
        "brand",
        "tracking_mode",
        "is_active",
    )
    list_filter = ("product_type", "tracking_mode", "requires_cold_chain", "is_active")
    search_fields = ("code", "manufacturer_code", "name", "regulatory_registration")
    autocomplete_fields = ("category", "brand", "stock_uom")
    fieldsets = (
        (
            "Identificación",
            {
                "fields": (
                    "code",
                    "manufacturer_code",
                    "name",
                    "description",
                    "product_type",
                    "category",
                    "brand",
                    "stock_uom",
                )
            },
        ),
        (
            "Trazabilidad y conservación",
            {
                "fields": (
                    "tracking_mode",
                    "requires_expiry_control",
                    "requires_cold_chain",
                    "minimum_storage_temperature_c",
                    "maximum_storage_temperature_c",
                    "shelf_life_days",
                    "regulatory_registration",
                )
            },
        ),
        ("Control", {"fields": ("is_active",)}),
        ("Auditoría", {"fields": ("created_at", "updated_at", "created_by", "updated_by")}),
    )
