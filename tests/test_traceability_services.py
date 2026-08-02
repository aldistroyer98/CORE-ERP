from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from apps.audit.models import InventoryAuditEvent, TraceabilityAuditEvent
from apps.inventory.models import StockBalance, StockLedgerEntry, StockMovement, StockMovementLine
from apps.inventory.services import post_stock_movement, reverse_stock_movement
from apps.traceability.models import Batch, QualityInspection, QualityStatus, SerialNumber
from apps.traceability.services import (
    post_quality_inspection,
    reverse_quality_inspection,
    suggest_fefo_allocation,
)

pytestmark = pytest.mark.django_db


def traced_movement(
    movement_type,
    *,
    actor,
    product,
    quantity,
    identity,
    source=None,
    source_location=None,
    source_quality="",
    destination=None,
    destination_location=None,
    destination_quality="",
    reason="",
):
    movement = StockMovement.objects.create(
        movement_type=movement_type,
        reason=reason,
        created_by=actor,
        updated_by=actor,
    )
    StockMovementLine.objects.create(
        movement=movement,
        line_number=1,
        product=product,
        batch=identity if isinstance(identity, Batch) else None,
        serial_number=identity if isinstance(identity, SerialNumber) else None,
        quantity=Decimal(quantity),
        source_warehouse=source,
        source_location=source_location,
        source_quality_status=source_quality,
        destination_warehouse=destination,
        destination_location=destination_location,
        destination_quality_status=destination_quality,
    )
    return movement


def inspection_for(
    identity,
    *,
    warehouse,
    location=None,
    source_quality=QualityStatus.QUARANTINE,
    decision=QualityInspection.Decision.RELEASE,
    quantity="1",
    actor=None,
):
    return QualityInspection.objects.create(
        batch=identity if isinstance(identity, Batch) else None,
        serial_number=identity if isinstance(identity, SerialNumber) else None,
        warehouse=warehouse,
        location=location,
        source_quality_status=source_quality,
        decision=decision,
        quantity=Decimal(quantity),
        reason="Decisión documentada",
        created_by=actor,
        updated_by=actor,
    )


def test_batch_receipt_partial_quality_change_and_reversal(
    inventory_actor,
    batch_product,
    active_batch,
    inventory_warehouse,
    inventory_location,
):
    receipt = traced_movement(
        StockMovement.MovementType.RECEIPT,
        actor=inventory_actor,
        product=batch_product,
        quantity="10",
        identity=active_batch,
        destination=inventory_warehouse,
        destination_location=inventory_location,
        destination_quality=QualityStatus.QUARANTINE,
    )
    posting = post_stock_movement(receipt, inventory_actor)
    assert posting.already_posted is False
    assert post_stock_movement(receipt, inventory_actor).already_posted is True
    quarantine = StockBalance.objects.get(
        batch=active_batch, quality_status=QualityStatus.QUARANTINE
    )
    assert quarantine.physical_quantity == 10
    assert quarantine.blocked_quantity == 10
    assert quarantine.available_quantity == 0
    assert quarantine.allocatable_quantity == 0

    inspection = inspection_for(
        active_batch,
        warehouse=inventory_warehouse,
        location=inventory_location,
        quantity="4",
        actor=inventory_actor,
    )
    result = post_quality_inspection(inspection, inventory_actor)
    assert result.already_posted is False
    assert result.movement.movement_type == StockMovement.MovementType.QUALITY_CHANGE
    assert post_quality_inspection(inspection, inventory_actor).already_posted is True
    inspection.refresh_from_db()
    assert inspection.status == QualityInspection.Status.POSTED
    assert inspection.generated_movement == result.movement
    assert (
        StockBalance.objects.get(
            batch=active_batch, quality_status=QualityStatus.QUARANTINE
        ).physical_quantity
        == 6
    )
    released = StockBalance.objects.get(batch=active_batch, quality_status=QualityStatus.RELEASED)
    assert released.physical_quantity == 4
    assert released.blocked_quantity == 0
    assert (
        sum(
            StockBalance.objects.filter(batch=active_batch).values_list(
                "physical_quantity", flat=True
            ),
            Decimal("0"),
        )
        == 10
    )
    assert StockLedgerEntry.objects.filter(movement=result.movement).count() == 2
    assert (
        sum(
            StockLedgerEntry.objects.filter(movement=result.movement).values_list(
                "quantity_delta", flat=True
            ),
            Decimal("0"),
        )
        == 0
    )
    with pytest.raises(ValidationError, match="inspección"):
        reverse_stock_movement(result.movement, inventory_actor, "No permitido")

    reversal = reverse_quality_inspection(inspection, inventory_actor, "Decisión anulada")
    inspection.refresh_from_db()
    assert reversal.movement_type == StockMovement.MovementType.REVERSAL
    assert inspection.status == QualityInspection.Status.REVERSED
    assert (
        StockBalance.objects.get(
            batch=active_batch, quality_status=QualityStatus.QUARANTINE
        ).physical_quantity
        == 10
    )
    assert (
        StockBalance.objects.get(
            batch=active_batch, quality_status=QualityStatus.RELEASED
        ).physical_quantity
        == 0
    )
    with pytest.raises(ValidationError, match="ya fue revertida"):
        reverse_quality_inspection(inspection, inventory_actor, "Otra")
    assert TraceabilityAuditEvent.objects.filter(
        inspection=inspection,
        event_type=TraceabilityAuditEvent.EventType.INSPECTION_POSTED,
    ).exists()


def test_quality_rejects_permissions_stock_and_invalid_state(
    django_user_model,
    inventory_actor,
    active_batch,
    inventory_warehouse,
):
    inspection = inspection_for(active_batch, warehouse=inventory_warehouse)
    user = django_user_model.objects.create_user(username="quality-none")
    with pytest.raises(PermissionDenied, match="permiso"):
        post_quality_inspection(inspection, user)
    with pytest.raises(ValidationError, match="stock suficiente"):
        post_quality_inspection(inspection, inventory_actor)
    assert TraceabilityAuditEvent.objects.filter(
        inspection=inspection,
        event_type=TraceabilityAuditEvent.EventType.INSPECTION_REJECTED,
    ).exists()
    with pytest.raises(ValidationError, match="publicada"):
        reverse_quality_inspection(inspection, inventory_actor, "No publicada")


def test_serial_receipt_transfer_issue_and_single_unit_invariant(
    inventory_actor,
    serial_product,
    active_serial,
    inventory_warehouse,
    inventory_location,
    second_inventory_warehouse,
    second_inventory_location,
):
    receipt = traced_movement(
        StockMovement.MovementType.RECEIPT,
        actor=inventory_actor,
        product=serial_product,
        quantity="1",
        identity=active_serial,
        destination=inventory_warehouse,
        destination_location=inventory_location,
        destination_quality=QualityStatus.QUARANTINE,
    )
    post_stock_movement(receipt, inventory_actor)
    duplicate = traced_movement(
        StockMovement.MovementType.RECEIPT,
        actor=inventory_actor,
        product=serial_product,
        quantity="1",
        identity=active_serial,
        destination=second_inventory_warehouse,
        destination_location=second_inventory_location,
        destination_quality=QualityStatus.QUARANTINE,
    )
    with pytest.raises(ValidationError, match="máximo una unidad"):
        post_stock_movement(duplicate, inventory_actor)

    inspection = inspection_for(
        active_serial,
        warehouse=inventory_warehouse,
        location=inventory_location,
        actor=inventory_actor,
    )
    post_quality_inspection(inspection, inventory_actor)
    transfer = traced_movement(
        StockMovement.MovementType.TRANSFER,
        actor=inventory_actor,
        product=serial_product,
        quantity="1",
        identity=active_serial,
        source=inventory_warehouse,
        source_location=inventory_location,
        source_quality=QualityStatus.RELEASED,
        destination=second_inventory_warehouse,
        destination_location=second_inventory_location,
        destination_quality=QualityStatus.RELEASED,
    )
    post_stock_movement(transfer, inventory_actor)
    active_serial.refresh_from_db()
    assert active_serial.has_stock is True
    assert active_serial.current_warehouse == second_inventory_warehouse
    assert active_serial.current_location == second_inventory_location
    assert active_serial.current_quality_status == QualityStatus.RELEASED
    assert active_serial.last_movement == transfer
    assert active_serial.history.count() == 5

    issue = traced_movement(
        StockMovement.MovementType.ISSUE,
        actor=inventory_actor,
        product=serial_product,
        quantity="1",
        identity=active_serial,
        source=second_inventory_warehouse,
        source_location=second_inventory_location,
        source_quality=QualityStatus.RELEASED,
    )
    post_stock_movement(issue, inventory_actor)
    assert active_serial.has_stock is False
    assert active_serial.current_warehouse is None


def test_batch_issue_expiry_transfer_quality_and_traceable_reversal(
    inventory_actor,
    batch_product,
    active_batch,
    inventory_warehouse,
    second_inventory_warehouse,
):
    adjustment = traced_movement(
        StockMovement.MovementType.ADJUSTMENT_IN,
        actor=inventory_actor,
        product=batch_product,
        quantity="5",
        identity=active_batch,
        destination=inventory_warehouse,
        destination_quality=QualityStatus.RELEASED,
        reason="Saldo inicial",
    )
    post_stock_movement(adjustment, inventory_actor)
    transfer = traced_movement(
        StockMovement.MovementType.TRANSFER,
        actor=inventory_actor,
        product=batch_product,
        quantity="2",
        identity=active_batch,
        source=inventory_warehouse,
        source_quality=QualityStatus.RELEASED,
        destination=second_inventory_warehouse,
        destination_quality=QualityStatus.RELEASED,
    )
    post_stock_movement(transfer, inventory_actor)
    reversal = reverse_stock_movement(transfer, inventory_actor, "Destino incorrecto")
    assert reversal.lines.get().batch == active_batch
    assert reversal.lines.get().source_quality_status == QualityStatus.RELEASED

    active_batch.expiry_date = timezone.localdate() - timedelta(days=1)
    active_batch.save()
    issue = traced_movement(
        StockMovement.MovementType.ISSUE,
        actor=inventory_actor,
        product=batch_product,
        quantity="1",
        identity=active_batch,
        source=inventory_warehouse,
        source_quality=QualityStatus.RELEASED,
    )
    with pytest.raises(ValidationError, match="vencido"):
        post_stock_movement(issue, inventory_actor)
    balance = StockBalance.objects.get(
        batch=active_batch,
        warehouse=inventory_warehouse,
        quality_status=QualityStatus.RELEASED,
    )
    assert balance.available_quantity == 5
    assert balance.allocatable_quantity == 0
    assert StockBalance.objects.allocatable().filter(batch=active_batch).count() == 0


def test_fefo_orders_splits_reports_shortage_and_never_writes(
    inventory_actor, batch_product, inventory_warehouse, inventory_location
):
    today = timezone.localdate()
    batches = [
        Batch.objects.create(
            product=batch_product,
            code=code,
            manufacturing_date=today - timedelta(days=offset),
            expiry_date=today + timedelta(days=expiry),
        )
        for code, offset, expiry in (("LATE", 20, 60), ("FIRST", 10, 10), ("MID", 30, 30))
    ]
    for batch, quantity in zip(batches, ("4", "3", "5"), strict=True):
        movement = traced_movement(
            StockMovement.MovementType.ADJUSTMENT_IN,
            actor=inventory_actor,
            product=batch_product,
            quantity=quantity,
            identity=batch,
            destination=inventory_warehouse,
            destination_location=inventory_location,
            destination_quality=QualityStatus.RELEASED,
            reason="Carga FEFO",
        )
        post_stock_movement(movement, inventory_actor)
    movement_count = StockMovement.objects.count()
    suggestion = suggest_fefo_allocation(
        product=batch_product,
        quantity=Decimal("10"),
        warehouse=inventory_warehouse,
        location=inventory_location,
    )
    assert [item.batch.code for item in suggestion.allocations] == ["FIRST", "MID", "LATE"]
    assert [item.suggested_quantity for item in suggestion.allocations] == [3, 5, 2]
    assert suggestion.allocated_quantity == 10
    assert suggestion.missing_quantity == 0
    shortage = suggest_fefo_allocation(
        product=batch_product,
        quantity=20,
        warehouse=inventory_warehouse,
    )
    assert shortage.allocated_quantity == 12
    assert shortage.missing_quantity == 8
    assert StockMovement.objects.count() == movement_count
    with pytest.raises(ValidationError, match="controlado por lote"):
        suggest_fefo_allocation(product=None, quantity=1, warehouse=inventory_warehouse)
    with pytest.raises(ValidationError, match="positiva"):
        suggest_fefo_allocation(product=batch_product, quantity=0, warehouse=inventory_warehouse)


def test_inventory_and_traceability_audit_are_recorded_and_sanitized(
    inventory_actor, batch_product, active_batch, inventory_warehouse
):
    movement = traced_movement(
        StockMovement.MovementType.ADJUSTMENT_IN,
        actor=inventory_actor,
        product=batch_product,
        quantity="1",
        identity=active_batch,
        destination=inventory_warehouse,
        destination_quality=QualityStatus.RELEASED,
        reason="Auditoría",
    )
    post_stock_movement(movement, inventory_actor)
    event = InventoryAuditEvent.objects.get(
        movement=movement, event_type=InventoryAuditEvent.EventType.MOVEMENT_POSTED
    )
    assert event.actor == inventory_actor
    assert event.metadata["movement_type"] == StockMovement.MovementType.ADJUSTMENT_IN
