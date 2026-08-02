from django.contrib import admin

from .models import (
    ReservationLedgerEntry,
    StockReservation,
    StockReservationAllocation,
    StockReservationLine,
)


class ReadOnlyReservationAdmin(admin.ModelAdmin):
    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(StockReservation)
class StockReservationAdmin(ReadOnlyReservationAdmin):
    list_display = (
        "reservation_number",
        "commercial_request",
        "status",
        "reservation_mode",
        "preferred_warehouse",
        "reserved_by",
        "reserved_at",
        "expires_at",
    )
    list_filter = ("status", "reservation_mode", "reserved_at", "expires_at")
    search_fields = (
        "id",
        "commercial_request__id",
        "commercial_request__customer_legal_name_snapshot",
    )
    list_select_related = (
        "commercial_request",
        "preferred_warehouse",
        "reserved_by",
    )


@admin.register(StockReservationLine)
class StockReservationLineAdmin(ReadOnlyReservationAdmin):
    list_display = (
        "reservation",
        "line_number",
        "product",
        "requested_quantity_snapshot",
    )
    search_fields = ("reservation__id", "product__code")
    list_select_related = ("reservation", "product")


@admin.register(StockReservationAllocation)
class StockReservationAllocationAdmin(ReadOnlyReservationAdmin):
    list_display = (
        "reservation_line",
        "product",
        "warehouse",
        "batch",
        "serial_number",
        "quantity",
        "active_quantity",
        "consumed_quantity",
        "status",
    )
    list_filter = ("status", "warehouse", "quality_status")
    search_fields = ("reservation_line__reservation__id", "product__code", "batch__code")
    list_select_related = (
        "reservation_line__reservation",
        "product",
        "warehouse",
        "batch",
        "serial_number",
    )


@admin.register(ReservationLedgerEntry)
class ReservationLedgerEntryAdmin(ReadOnlyReservationAdmin):
    list_display = (
        "effective_at",
        "reservation",
        "event_type",
        "quantity_delta",
        "reserved_balance_after",
        "actor",
    )
    list_filter = ("event_type", "effective_at")
    search_fields = ("reservation__id", "stock_balance__product__code")
    list_select_related = ("reservation", "stock_balance", "actor")
