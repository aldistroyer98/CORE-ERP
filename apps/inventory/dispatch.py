from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.audit.models import InventoryAuditEvent
from apps.audit.services import record_inventory_event
from apps.traceability.models import QualityStatus

from .models import StockBalance, StockLedgerEntry, StockMovement, StockMovementLine


@dataclass(frozen=True)
class ReservedDispatchResult:
    movement: StockMovement
    movement_lines_by_shipment_line: dict[int, StockMovementLine]
    reserved_balance_after: dict[int, Decimal]


def post_reserved_dispatch(
    *,
    shipment,
    shipment_lines,
    balances_by_id: dict[int, StockBalance],
    allocations_by_id: dict[int, object],
    actor,
) -> ReservedDispatchResult:
    """Post a reserved ISSUE inside the dispatch transaction.

    This is intentionally not a variant of the ordinary posting API. The caller
    must have locked and validated the complete Shipment graph first.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("El despacho reservado exige una transacción activa.")
    if shipment is None:
        raise ValidationError("El despacho reservado exige un Shipment validado.")
    if shipment.status != shipment.Status.READY:
        raise ValidationError("Solo un Shipment READY puede publicar la salida reservada.")

    lines = list(shipment_lines)
    if not lines:
        raise ValidationError("El despacho no contiene líneas preparadas.")

    quantities_by_balance: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    quantities_by_allocation: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    shipment_lines_by_balance: dict[int, list] = defaultdict(list)
    for line in lines:
        allocation = allocations_by_id.get(line.reservation_allocation_id)
        if allocation is None or allocation.stock_balance_id not in balances_by_id:
            raise ValidationError("La línea no tiene una asignación y saldo bloqueados.")
        if allocation.reservation_line.reservation_id != shipment.fulfillment_order.reservation_id:
            raise ValidationError("La asignación pertenece a otra reserva.")
        if line.shipment_id != shipment.pk:
            raise ValidationError("La línea pertenece a otro Shipment.")
        if line.quantity <= 0:
            raise ValidationError("La cantidad de despacho debe ser positiva.")
        dimensions = (
            line.product_id,
            line.warehouse_id,
            line.location_id,
            line.batch_id,
            line.serial_number_id,
            line.quality_status,
        )
        expected = (
            allocation.product_id,
            allocation.warehouse_id,
            allocation.location_id,
            allocation.batch_id,
            allocation.serial_number_id,
            allocation.quality_status,
        )
        if dimensions != expected or line.quality_status != QualityStatus.RELEASED:
            raise ValidationError("Las dimensiones de despacho no coinciden con la reserva.")
        quantities_by_balance[allocation.stock_balance_id] += line.quantity
        quantities_by_allocation[allocation.pk] += line.quantity
        shipment_lines_by_balance[allocation.stock_balance_id].append(line)

    for allocation_id, quantity in quantities_by_allocation.items():
        allocation = allocations_by_id[allocation_id]
        if quantity > allocation.active_quantity:
            raise ValidationError("La salida supera el remanente activo de la asignación.")

    now = timezone.now()
    final_by_balance: dict[int, tuple[Decimal, Decimal]] = {}
    for balance_id in sorted(quantities_by_balance):
        balance = balances_by_id[balance_id]
        quantity = quantities_by_balance[balance_id]
        if balance.quality_status != QualityStatus.RELEASED or balance.blocked_quantity != 0:
            raise ValidationError("Solo stock liberado puede despacharse.")
        if quantity > balance.physical_quantity:
            raise ValidationError("El stock físico es insuficiente para el despacho.")
        if quantity > balance.reserved_quantity:
            raise ValidationError("El saldo reservado es insuficiente para el despacho.")
        final_physical = balance.physical_quantity - quantity
        final_reserved = balance.reserved_quantity - quantity
        if final_physical < 0 or final_reserved < 0 or final_reserved > final_physical:
            raise ValidationError("El despacho produciría una cantidad negativa o incoherente.")
        final_by_balance[balance_id] = (final_physical, final_reserved)

    movement = StockMovement(
        movement_type=StockMovement.MovementType.ISSUE,
        status=StockMovement.Status.DRAFT,
        reference_number=shipment.shipment_number,
        external_reference=shipment.dispatch_guide_reference,
        reason="Despacho de stock reservado",
        notes=f"Fulfillment {shipment.fulfillment_order.fulfillment_number}",
        created_by=actor,
        updated_by=actor,
    )
    movement.full_clean()
    movement.save(force_insert=True)

    movement_lines_by_shipment_line: dict[int, StockMovementLine] = {}
    for line_number, balance_id in enumerate(sorted(quantities_by_balance), start=1):
        balance = balances_by_id[balance_id]
        quantity = quantities_by_balance[balance_id]
        movement_line = StockMovementLine(
            movement=movement,
            line_number=line_number,
            product_id=balance.product_id,
            batch_id=balance.batch_id,
            serial_number_id=balance.serial_number_id,
            quantity=quantity,
            source_warehouse_id=balance.warehouse_id,
            source_location_id=balance.location_id,
            source_quality_status=balance.quality_status,
            notes=f"Salida reservada de {shipment.shipment_number}",
        )
        movement_line.full_clean()
        movement_line.save(force_insert=True)
        for shipment_line in shipment_lines_by_balance[balance_id]:
            movement_lines_by_shipment_line[shipment_line.pk] = movement_line
        ledger = StockLedgerEntry(
            effective_at=now,
            movement=movement,
            movement_line=movement_line,
            entry_side=StockLedgerEntry.EntrySide.SOURCE,
            product_id=balance.product_id,
            warehouse_id=balance.warehouse_id,
            location_id=balance.location_id,
            batch_id=balance.batch_id,
            serial_number_id=balance.serial_number_id,
            quality_status=balance.quality_status,
            quantity_delta=-quantity,
            balance_after=final_by_balance[balance_id][0],
            actor=actor,
        )
        ledger._inventory_service_write = True
        ledger.full_clean()
        ledger.save(force_insert=True)

    for balance_id in sorted(quantities_by_balance):
        final_physical, final_reserved = final_by_balance[balance_id]
        StockBalance.objects.filter(pk=balance_id).update(
            physical_quantity=final_physical,
            reserved_quantity=final_reserved,
            updated_at=now,
        )

    StockMovement.objects.filter(pk=movement.pk).update(
        status=StockMovement.Status.POSTED,
        effective_at=now,
        posted_at=now,
        posted_by=actor,
        updated_by=actor,
        updated_at=now,
    )
    movement.refresh_from_db()
    record_inventory_event(
        InventoryAuditEvent.EventType.MOVEMENT_POSTED,
        movement=movement,
        actor=actor,
        metadata={
            "movement_type": movement.movement_type,
            "line_count": len(
                {line.pk for line in movement_lines_by_shipment_line.values()}
            ),
            "shipment_id": shipment.pk,
        },
    )
    return ReservedDispatchResult(
        movement=movement,
        movement_lines_by_shipment_line=movement_lines_by_shipment_line,
        reserved_balance_after={
            balance_id: final_reserved
            for balance_id, (_, final_reserved) in final_by_balance.items()
        },
    )
