from django.contrib import admin

from .models import (
    DeliveryEvidence,
    ReservationConsumption,
    Shipment,
    ShipmentLine,
    ShipmentPackage,
)


class ReadOnlyShippingAdmin(admin.ModelAdmin):
    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(Shipment)
class ShipmentAdmin(ReadOnlyShippingAdmin):
    list_display = (
        "shipment_number",
        "fulfillment_order",
        "origin_warehouse",
        "status",
        "dispatched_at",
        "delivered_at",
    )
    list_filter = ("status", "shipment_type", "origin_warehouse")
    search_fields = ("id", "tracking_reference", "dispatch_guide_reference")


@admin.register(ShipmentPackage)
class ShipmentPackageAdmin(ReadOnlyShippingAdmin):
    list_display = ("shipment", "package", "created_at")


@admin.register(ShipmentLine)
class ShipmentLineAdmin(ReadOnlyShippingAdmin):
    list_display = ("shipment", "product", "warehouse", "quantity", "stock_movement_line")
    list_filter = ("warehouse", "quality_status")


@admin.register(ReservationConsumption)
class ReservationConsumptionAdmin(ReadOnlyShippingAdmin):
    list_display = ("allocation", "shipment_line", "quantity", "consumed_at", "consumed_by")


@admin.register(DeliveryEvidence)
class DeliveryEvidenceAdmin(ReadOnlyShippingAdmin):
    list_display = ("shipment", "evidence_type", "uploaded_at", "uploaded_by")
    list_filter = ("evidence_type", "uploaded_at")
