from django.contrib import admin

from apps.audit.models import InventoryAuditEvent
from apps.audit.services import record_inventory_event

from .models import StockBalance, StockLedgerEntry, StockMovement, StockMovementLine


class StockMovementLineInline(admin.TabularInline):
    model = StockMovementLine
    extra = 0
    fields = (
        "line_number",
        "product",
        "quantity",
        "source_warehouse",
        "source_location",
        "destination_warehouse",
        "destination_location",
        "notes",
    )

    def has_add_permission(self, request, obj=None) -> bool:
        return bool(obj and obj.status == StockMovement.Status.DRAFT)

    def has_change_permission(self, request, obj=None) -> bool:
        return bool(obj and obj.status == StockMovement.Status.DRAFT)

    def has_delete_permission(self, request, obj=None) -> bool:
        return bool(obj and obj.status == StockMovement.Status.DRAFT)


@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):
    list_display = (
        "display_id",
        "movement_type",
        "status",
        "reference_number",
        "effective_at",
        "posted_by",
    )
    list_filter = ("movement_type", "status", "effective_at")
    search_fields = ("id", "reference_number", "external_reference", "reason")
    readonly_fields = (
        "status",
        "effective_at",
        "posted_at",
        "posted_by",
        "reversed_at",
        "reversed_by",
        "reverses",
        "created_at",
        "updated_at",
        "created_by",
        "updated_by",
    )
    inlines = (StockMovementLineInline,)
    fieldsets = (
        (
            "Movimiento",
            {
                "fields": (
                    "movement_type",
                    "status",
                    "reference_number",
                    "external_reference",
                    "reason",
                    "notes",
                )
            },
        ),
        (
            "Publicación y reversión",
            {
                "fields": (
                    "effective_at",
                    "posted_at",
                    "posted_by",
                    "reversed_at",
                    "reversed_by",
                    "reverses",
                )
            },
        ),
        ("Auditoría", {"fields": ("created_at", "updated_at", "created_by", "updated_by")}),
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return obj is None or obj.status == StockMovement.Status.DRAFT

    def has_delete_permission(self, request, obj=None) -> bool:
        return bool(obj and obj.status == StockMovement.Status.DRAFT)

    def save_model(self, request, obj, form, change) -> None:
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)
        record_inventory_event(
            InventoryAuditEvent.EventType.MOVEMENT_UPDATED,
            movement=obj,
            actor=request.user,
            metadata={"source": "admin"},
        )


@admin.register(StockMovementLine)
class StockMovementLineAdmin(admin.ModelAdmin):
    list_display = ("movement", "line_number", "product", "quantity")
    list_filter = ("movement__status",)
    search_fields = ("movement__id", "product__code", "product__name")
    autocomplete_fields = (
        "movement",
        "product",
        "source_warehouse",
        "source_location",
        "destination_warehouse",
        "destination_location",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return obj is None or obj.movement.status == StockMovement.Status.DRAFT

    def has_delete_permission(self, request, obj=None) -> bool:
        return bool(obj and obj.movement.status == StockMovement.Status.DRAFT)

    def save_model(self, request, obj, form, change) -> None:
        super().save_model(request, obj, form, change)
        record_inventory_event(
            InventoryAuditEvent.EventType.MOVEMENT_UPDATED,
            movement=obj.movement,
            actor=request.user,
            metadata={"source": "admin", "line_number": obj.line_number},
        )


class ReadOnlyInventoryAdmin(admin.ModelAdmin):
    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(StockBalance)
class StockBalanceAdmin(ReadOnlyInventoryAdmin):
    list_display = (
        "product",
        "warehouse",
        "location",
        "physical_quantity",
        "reserved_quantity",
        "blocked_quantity",
        "available_quantity",
    )
    list_filter = ("warehouse",)
    search_fields = ("product__code", "product__name", "warehouse__code", "location__code")
    readonly_fields = (
        "product",
        "warehouse",
        "location",
        "physical_quantity",
        "reserved_quantity",
        "blocked_quantity",
        "updated_at",
    )


@admin.register(StockLedgerEntry)
class StockLedgerEntryAdmin(ReadOnlyInventoryAdmin):
    list_display = (
        "effective_at",
        "movement",
        "product",
        "warehouse",
        "location",
        "quantity_delta",
        "balance_after",
    )
    list_filter = ("entry_side", "warehouse", "effective_at")
    search_fields = ("movement__id", "product__code", "warehouse__code", "location__code")
    readonly_fields = (
        "created_at",
        "effective_at",
        "movement",
        "movement_line",
        "entry_side",
        "product",
        "warehouse",
        "location",
        "quantity_delta",
        "balance_after",
        "actor",
    )
