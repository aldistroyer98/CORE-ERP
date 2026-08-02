from django.contrib import admin

from apps.common.admin import ProtectedMasterAdmin

from .models import Customer, CustomerAddress, CustomerContact


@admin.register(Customer)
class CustomerAdmin(ProtectedMasterAdmin):
    list_display = (
        "code",
        "document_type",
        "document_number",
        "legal_name",
        "customer_type",
        "is_active",
    )
    list_filter = ("document_type", "customer_type", "is_active")
    search_fields = ("code", "document_number", "legal_name", "trade_name")
    fieldsets = (
        (
            "Identificación",
            {
                "fields": (
                    "code",
                    "document_type",
                    "document_number",
                    "legal_name",
                    "trade_name",
                    "customer_type",
                )
            },
        ),
        ("Contacto general", {"fields": ("phone", "email", "notes")}),
        ("Control", {"fields": ("is_active",)}),
        ("Auditoría", {"fields": ("created_at", "updated_at", "created_by", "updated_by")}),
    )


@admin.register(CustomerContact)
class CustomerContactAdmin(ProtectedMasterAdmin):
    list_display = ("customer", "last_name", "first_name", "is_primary", "is_active")
    list_filter = ("is_primary", "is_active")
    search_fields = ("customer__code", "first_name", "last_name", "email", "phone", "mobile")
    autocomplete_fields = ("customer",)
    fieldsets = (
        (
            "Contacto",
            {
                "fields": (
                    "customer",
                    "first_name",
                    "last_name",
                    "job_title",
                    "email",
                    "phone",
                    "mobile",
                    "is_primary",
                )
            },
        ),
        ("Control", {"fields": ("is_active",)}),
        ("Auditoría", {"fields": ("created_at", "updated_at", "created_by", "updated_by")}),
    )


@admin.register(CustomerAddress)
class CustomerAddressAdmin(ProtectedMasterAdmin):
    list_display = (
        "customer",
        "label",
        "address_type",
        "district",
        "is_primary_delivery",
        "is_active",
    )
    list_filter = ("address_type", "is_primary_delivery", "is_active")
    search_fields = ("customer__code", "label", "address_line_1", "district", "province")
    autocomplete_fields = ("customer",)
    fieldsets = (
        (
            "Dirección",
            {
                "fields": (
                    "customer",
                    "label",
                    "address_type",
                    "address_line_1",
                    "address_line_2",
                    "district",
                    "province",
                    "department",
                    "postal_code",
                    "country",
                    "reference",
                )
            },
        ),
        (
            "Entrega",
            {
                "fields": (
                    "contact_name",
                    "contact_phone",
                    "latitude",
                    "longitude",
                    "is_primary_delivery",
                )
            },
        ),
        ("Control", {"fields": ("is_active",)}),
        ("Auditoría", {"fields": ("created_at", "updated_at", "created_by", "updated_by")}),
    )
