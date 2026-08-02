from django.contrib import admin

from .models import CommercialRequest, CommercialRequestLine, CommercialRequestStatusHistory


class CommercialRequestLineInline(admin.TabularInline):
    model = CommercialRequestLine
    extra = 0
    can_delete = False
    readonly_fields = (
        "line_number",
        "product",
        "requested_quantity",
        "notes",
        "product_code_snapshot",
        "product_name_snapshot",
        "uom_code_snapshot",
        "uom_name_snapshot",
    )

    def has_add_permission(self, request, obj=None) -> bool:
        return False


@admin.register(CommercialRequest)
class CommercialRequestAdmin(admin.ModelAdmin):
    list_display = (
        "request_number",
        "customer",
        "status",
        "priority",
        "sales_advisor",
        "assigned_operator",
        "version",
    )
    list_filter = ("status", "priority", "created_at")
    search_fields = (
        "id",
        "customer__legal_name",
        "customer__document_number",
        "customer_legal_name_snapshot",
    )
    readonly_fields = tuple(field.name for field in CommercialRequest._meta.fields)
    inlines = (CommercialRequestLineInline,)

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(CommercialRequestStatusHistory)
class CommercialRequestStatusHistoryAdmin(admin.ModelAdmin):
    list_display = ("request", "from_status", "to_status", "actor", "request_version", "created_at")
    list_filter = ("to_status", "created_at")
    search_fields = ("request__id", "actor__username", "note")
    readonly_fields = tuple(field.name for field in CommercialRequestStatusHistory._meta.fields)

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False
