from django.contrib import admin

from .models import (
    CommercialRequestAuditEvent,
    FulfillmentAuditEvent,
    InventoryAuditEvent,
    MasterDataAuditEvent,
    ReservationAuditEvent,
    SecurityAuditEvent,
    TraceabilityAuditEvent,
)


@admin.register(FulfillmentAuditEvent)
class FulfillmentAuditEventAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "event_type",
        "fulfillment_order",
        "shipment",
        "warehouse",
        "actor",
    )
    list_filter = ("event_type", "warehouse", "created_at")
    search_fields = (
        "fulfillment_order__id",
        "picking_list__id",
        "shipment__id",
        "warehouse__code",
        "actor__username",
    )
    readonly_fields = (
        "created_at",
        "event_type",
        "fulfillment_order",
        "picking_list",
        "shipment",
        "warehouse",
        "actor",
        "metadata",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(ReservationAuditEvent)
class ReservationAuditEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "event_type", "reservation", "commercial_request", "actor")
    list_filter = ("event_type", "created_at")
    search_fields = (
        "reservation__id",
        "commercial_request__id",
        "commercial_request__customer_legal_name_snapshot",
        "actor__username",
    )
    readonly_fields = (
        "created_at",
        "event_type",
        "reservation",
        "commercial_request",
        "actor",
        "metadata",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(CommercialRequestAuditEvent)
class CommercialRequestAuditEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "event_type", "commercial_request", "request_version", "actor")
    list_filter = ("event_type", "created_at")
    search_fields = (
        "commercial_request__id",
        "commercial_request__customer_legal_name_snapshot",
        "actor__username",
    )
    readonly_fields = (
        "created_at",
        "event_type",
        "commercial_request",
        "request_version",
        "actor",
        "metadata",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(SecurityAuditEvent)
class SecurityAuditEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "event_type", "actor", "target_user", "ip_address")
    list_filter = ("event_type", "created_at")
    search_fields = ("actor__username", "target_user__username", "ip_address")
    readonly_fields = (
        "created_at",
        "event_type",
        "actor",
        "target_user",
        "ip_address",
        "user_agent",
        "metadata",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(MasterDataAuditEvent)
class MasterDataAuditEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "action", "entity_type", "object_repr", "actor")
    list_filter = ("action", "entity_type", "created_at")
    search_fields = ("object_repr", "object_id", "actor__username")
    readonly_fields = (
        "created_at",
        "actor",
        "action",
        "entity_type",
        "object_id",
        "object_repr",
        "changes",
        "metadata",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(InventoryAuditEvent)
class InventoryAuditEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "event_type", "movement", "actor")
    list_filter = ("event_type", "created_at")
    search_fields = ("movement__id", "actor__username")
    readonly_fields = ("created_at", "event_type", "movement", "actor", "metadata")

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(TraceabilityAuditEvent)
class TraceabilityAuditEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "event_type", "batch", "serial_number", "inspection", "actor")
    list_filter = ("event_type", "created_at")
    search_fields = (
        "batch__code",
        "serial_number__serial_number",
        "inspection__id",
        "actor__username",
    )
    readonly_fields = (
        "created_at",
        "event_type",
        "batch",
        "serial_number",
        "inspection",
        "actor",
        "metadata",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False
