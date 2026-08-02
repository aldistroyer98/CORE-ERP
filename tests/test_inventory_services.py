from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from apps.audit.models import InventoryAuditEvent
from apps.catalog.models import Product
from apps.inventory.models import StockBalance, StockLedgerEntry, StockMovement, StockMovementLine
from apps.inventory.services import post_stock_movement, reverse_stock_movement

pytestmark = pytest.mark.django_db


def balance_for(product, warehouse, location=None):
    return StockBalance.objects.get(product=product, warehouse=warehouse, location=location)


def test_receipt_posts_balance_ledger_and_is_idempotent(
    movement_factory,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    inventory_location,
):
    movement = movement_factory(
        StockMovement.MovementType.RECEIPT,
        quantity=100,
        destination_warehouse=inventory_warehouse,
        destination_location=inventory_location,
    )

    first = post_stock_movement(movement, inventory_actor)
    second = post_stock_movement(movement, inventory_actor)

    balance = balance_for(inventory_product, inventory_warehouse, inventory_location)
    entry = StockLedgerEntry.objects.get(movement=movement)
    assert first.already_posted is False
    assert second.already_posted is True
    assert balance.physical_quantity == Decimal("100")
    assert balance.available_quantity == Decimal("100")
    assert entry.quantity_delta == Decimal("100")
    assert entry.balance_after == Decimal("100")
    assert StockLedgerEntry.objects.filter(movement=movement).count() == 1
    assert (
        InventoryAuditEvent.objects.filter(
            movement=movement, event_type=InventoryAuditEvent.EventType.MOVEMENT_POSTED
        ).count()
        == 1
    )


def test_issue_reduces_stock_and_insufficient_issue_is_atomic(
    movement_factory, inventory_actor, inventory_product, inventory_warehouse
):
    receipt = movement_factory(
        StockMovement.MovementType.RECEIPT,
        quantity=100,
        destination_warehouse=inventory_warehouse,
    )
    post_stock_movement(receipt, inventory_actor)
    issue = movement_factory(
        StockMovement.MovementType.ISSUE,
        quantity=10,
        source_warehouse=inventory_warehouse,
    )
    post_stock_movement(issue, inventory_actor)
    assert balance_for(inventory_product, inventory_warehouse).physical_quantity == 90
    assert StockLedgerEntry.objects.get(movement=issue).quantity_delta == -10

    rejected = movement_factory(
        StockMovement.MovementType.ISSUE,
        quantity=91,
        source_warehouse=inventory_warehouse,
    )
    with pytest.raises(ValidationError, match="insuficiente"):
        post_stock_movement(rejected, inventory_actor)
    rejected.refresh_from_db()
    assert rejected.status == StockMovement.Status.DRAFT
    assert balance_for(inventory_product, inventory_warehouse).physical_quantity == 90
    assert not StockLedgerEntry.objects.filter(movement=rejected).exists()
    assert InventoryAuditEvent.objects.filter(
        movement=rejected, event_type=InventoryAuditEvent.EventType.POSTING_REJECTED
    ).exists()


def test_transfer_between_locations_preserves_enterprise_total(
    movement_factory,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    inventory_location,
    second_inventory_warehouse,
    second_inventory_location,
):
    receipt = movement_factory(
        StockMovement.MovementType.RECEIPT,
        quantity=50,
        destination_warehouse=inventory_warehouse,
        destination_location=inventory_location,
    )
    post_stock_movement(receipt, inventory_actor)
    transfer = movement_factory(
        StockMovement.MovementType.TRANSFER,
        quantity=20,
        source_warehouse=inventory_warehouse,
        source_location=inventory_location,
        destination_warehouse=second_inventory_warehouse,
        destination_location=second_inventory_location,
    )

    post_stock_movement(transfer, inventory_actor)

    source = balance_for(inventory_product, inventory_warehouse, inventory_location)
    destination = balance_for(
        inventory_product, second_inventory_warehouse, second_inventory_location
    )
    assert (source.physical_quantity, destination.physical_quantity) == (30, 20)
    assert source.physical_quantity + destination.physical_quantity == 50
    assert list(
        StockLedgerEntry.objects.filter(movement=transfer)
        .order_by("entry_side")
        .values_list("quantity_delta", flat=True)
    ) == [Decimal("20"), Decimal("-20")]


def test_transfer_between_locations_in_same_warehouse(
    movement_factory,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    inventory_location,
):
    other_location = inventory_warehouse.locations.create(code="A-02")
    receipt = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
        destination_location=inventory_location,
    )
    post_stock_movement(receipt, inventory_actor)
    transfer = movement_factory(
        StockMovement.MovementType.TRANSFER,
        quantity=4,
        source_warehouse=inventory_warehouse,
        source_location=inventory_location,
        destination_warehouse=inventory_warehouse,
        destination_location=other_location,
    )
    post_stock_movement(transfer, inventory_actor)
    assert (
        balance_for(inventory_product, inventory_warehouse, inventory_location).physical_quantity
        == 6
    )
    assert (
        balance_for(inventory_product, inventory_warehouse, other_location).physical_quantity == 4
    )


def test_adjustments_require_permission_and_respect_stock(
    movement_factory,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    django_user_model,
):
    adjustment_in = movement_factory(
        StockMovement.MovementType.ADJUSTMENT_IN,
        quantity=8,
        destination_warehouse=inventory_warehouse,
        reason="Conteo físico",
    )
    post_stock_movement(adjustment_in, inventory_actor)
    adjustment_out = movement_factory(
        StockMovement.MovementType.ADJUSTMENT_OUT,
        quantity=3,
        source_warehouse=inventory_warehouse,
        reason="Corrección",
    )
    post_stock_movement(adjustment_out, inventory_actor)
    assert balance_for(inventory_product, inventory_warehouse).physical_quantity == 5

    unauthorized = django_user_model.objects.create_user(username="no-adjust")
    with pytest.raises(PermissionDenied):
        post_stock_movement(
            movement_factory(
                StockMovement.MovementType.ADJUSTMENT_IN,
                destination_warehouse=inventory_warehouse,
                reason="Sin permiso",
            ),
            unauthorized,
        )
    too_large = movement_factory(
        StockMovement.MovementType.ADJUSTMENT_OUT,
        quantity=6,
        source_warehouse=inventory_warehouse,
        reason="Conteo",
    )
    with pytest.raises(ValidationError, match="insuficiente"):
        post_stock_movement(too_large, inventory_actor)


def test_error_in_one_line_rolls_back_entire_publication(
    movement_factory,
    inventory_actor,
    inventory_product,
    inventory_category,
    inventory_uom,
    inventory_warehouse,
    second_inventory_warehouse,
):
    movement = movement_factory(
        StockMovement.MovementType.RECEIPT,
        quantity=5,
        destination_warehouse=inventory_warehouse,
    )
    invalid_product = Product.objects.create(
        code="BATCH-001",
        name="Producto por lote",
        product_type=Product.ProductType.REAGENT,
        category=inventory_category,
        stock_uom=inventory_uom,
        tracking_mode=Product.TrackingMode.BATCH,
    )
    StockMovementLine.objects.create(
        movement=movement,
        line_number=2,
        product=invalid_product,
        quantity=2,
        destination_warehouse=second_inventory_warehouse,
    )

    with pytest.raises(ValidationError, match="lote o serie"):
        post_stock_movement(movement, inventory_actor)

    movement.refresh_from_db()
    assert movement.status == StockMovement.Status.DRAFT
    assert not StockBalance.objects.exists()
    assert not StockLedgerEntry.objects.exists()


def test_reverse_receipt_and_prevent_second_reversal(
    movement_factory, inventory_actor, inventory_product, inventory_warehouse
):
    receipt = movement_factory(
        StockMovement.MovementType.RECEIPT,
        quantity=10,
        destination_warehouse=inventory_warehouse,
    )
    post_stock_movement(receipt, inventory_actor)

    reversal = reverse_stock_movement(receipt, inventory_actor, "Registro duplicado")

    receipt.refresh_from_db()
    assert receipt.status == StockMovement.Status.REVERSED
    assert reversal.status == StockMovement.Status.POSTED
    assert reversal.movement_type == StockMovement.MovementType.REVERSAL
    assert reversal.reverses == receipt
    assert balance_for(inventory_product, inventory_warehouse).physical_quantity == 0
    assert StockLedgerEntry.objects.filter(movement=receipt).count() == 1
    assert StockLedgerEntry.objects.filter(movement=reversal).count() == 1
    with pytest.raises(ValidationError, match="publicado"):
        reverse_stock_movement(receipt, inventory_actor, "Otra")
    with pytest.raises(ValidationError, match="reversión"):
        reverse_stock_movement(reversal, inventory_actor, "No permitido")


def test_reverse_issue_and_transfer(
    movement_factory,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    second_inventory_warehouse,
):
    receipt = movement_factory(
        StockMovement.MovementType.RECEIPT,
        quantity=20,
        destination_warehouse=inventory_warehouse,
    )
    post_stock_movement(receipt, inventory_actor)
    issue = movement_factory(
        StockMovement.MovementType.ISSUE,
        quantity=5,
        source_warehouse=inventory_warehouse,
    )
    post_stock_movement(issue, inventory_actor)
    reverse_stock_movement(issue, inventory_actor, "Salida anulada")
    assert balance_for(inventory_product, inventory_warehouse).physical_quantity == 20

    transfer = movement_factory(
        StockMovement.MovementType.TRANSFER,
        quantity=7,
        source_warehouse=inventory_warehouse,
        destination_warehouse=second_inventory_warehouse,
    )
    post_stock_movement(transfer, inventory_actor)
    reverse_stock_movement(transfer, inventory_actor, "Destino incorrecto")
    assert balance_for(inventory_product, inventory_warehouse).physical_quantity == 20
    assert balance_for(inventory_product, second_inventory_warehouse).physical_quantity == 0


def test_reversal_fails_when_original_receipt_stock_was_consumed(
    movement_factory, inventory_actor, inventory_product, inventory_warehouse
):
    receipt = movement_factory(
        StockMovement.MovementType.RECEIPT,
        quantity=10,
        destination_warehouse=inventory_warehouse,
    )
    post_stock_movement(receipt, inventory_actor)
    issue = movement_factory(
        StockMovement.MovementType.ISSUE,
        quantity=8,
        source_warehouse=inventory_warehouse,
    )
    post_stock_movement(issue, inventory_actor)

    with pytest.raises(ValidationError, match="insuficiente"):
        reverse_stock_movement(receipt, inventory_actor, "Ingreso incorrecto")

    receipt.refresh_from_db()
    assert receipt.status == StockMovement.Status.POSTED
    assert balance_for(inventory_product, inventory_warehouse).physical_quantity == 2
    assert not StockMovement.objects.filter(reverses=receipt).exists()
    assert InventoryAuditEvent.objects.filter(
        movement=receipt, event_type=InventoryAuditEvent.EventType.REVERSAL_REJECTED
    ).exists()
