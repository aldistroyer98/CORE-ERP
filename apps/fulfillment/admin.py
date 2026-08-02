from django.contrib import admin

from .models import FulfillmentOrder, Package, PackageItem, PickingLine, PickingList


class ReadOnlyFulfillmentAdmin(admin.ModelAdmin):
    """Expose operational history without creating a second transition path."""

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(FulfillmentOrder)
class FulfillmentOrderAdmin(ReadOnlyFulfillmentAdmin):
    list_display = (
        "fulfillment_number",
        "commercial_request",
        "reservation",
        "status",
        "released_at",
        "completed_at",
    )
    list_filter = ("status", "priority_snapshot", "allow_partial_fulfillment")
    search_fields = (
        "id",
        "commercial_request__id",
        "commercial_request__customer_legal_name_snapshot",
        "reservation__id",
    )
    list_select_related = ("commercial_request", "reservation", "released_by")


@admin.register(PickingList)
class PickingListAdmin(ReadOnlyFulfillmentAdmin):
    list_display = (
        "picking_number",
        "fulfillment_order",
        "warehouse",
        "wave_number",
        "status",
        "assigned_to",
    )
    list_filter = ("status", "warehouse")
    search_fields = ("id", "fulfillment_order__id", "warehouse__code")
    list_select_related = ("fulfillment_order", "warehouse", "assigned_to")


@admin.register(PickingLine)
class PickingLineAdmin(ReadOnlyFulfillmentAdmin):
    list_display = (
        "picking_list",
        "product",
        "warehouse",
        "reserved_quantity_snapshot",
        "picked_quantity",
        "verified_quantity",
        "discrepancy_type",
    )
    list_filter = ("warehouse", "quality_status", "discrepancy_type")
    search_fields = (
        "picking_list__id",
        "product__code",
        "batch__code",
        "serial_number__serial_number",
    )
    list_select_related = (
        "picking_list",
        "product",
        "warehouse",
        "batch",
        "serial_number",
    )


@admin.register(Package)
class PackageAdmin(ReadOnlyFulfillmentAdmin):
    list_display = (
        "package_code",
        "fulfillment_order",
        "origin_warehouse",
        "package_type",
        "status",
        "seal_number",
    )
    list_filter = ("status", "package_type", "origin_warehouse")
    search_fields = ("id", "fulfillment_order__id", "seal_number")
    list_select_related = ("fulfillment_order", "origin_warehouse")


@admin.register(PackageItem)
class PackageItemAdmin(ReadOnlyFulfillmentAdmin):
    list_display = ("package", "picking_line", "product", "batch", "serial_number", "quantity")
    search_fields = (
        "package__id",
        "product__code",
        "batch__code",
        "serial_number__serial_number",
    )
    list_select_related = ("package", "picking_line", "product", "batch", "serial_number")
