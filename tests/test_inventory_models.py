from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.catalog.models import Product
from apps.inventory.models import (
    StockBalance,
    StockLedgerEntry,
    StockMovement,
    StockMovementLine,
)
from apps.warehouses.models import Warehouse

pytestmark = pytest.mark.django_db


def line_for(movement, product, **overrides):
    values = {
        "movement": movement,
        "line_number": 1,
        "product": product,
        "quantity": Decimal("1"),
    }
    values.update(overrides)
    return StockMovementLine(**values)


def test_movement_defaults_identifier_and_date_rules(inventory_actor):
    movement = StockMovement(
        movement_type=StockMovement.MovementType.RECEIPT,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    movement.full_clean()
    movement.save()
    assert movement.status == StockMovement.Status.DRAFT
    assert movement.display_id == f"MOV-{movement.pk:08d}"

    movement.effective_at = timezone.now() + timedelta(minutes=1)
    with pytest.raises(ValidationError, match="futuro"):
        movement.full_clean()


@pytest.mark.parametrize(
    "movement_type",
    [StockMovement.MovementType.ADJUSTMENT_IN, StockMovement.MovementType.ADJUSTMENT_OUT],
)
def test_adjustment_requires_reason(movement_type):
    movement = StockMovement(movement_type=movement_type)
    with pytest.raises(ValidationError, match="motivo"):
        movement.full_clean()


def test_reversal_cannot_be_created_manually():
    movement = StockMovement(movement_type=StockMovement.MovementType.REVERSAL, reason="Error")
    with pytest.raises(ValidationError, match="automáticamente"):
        movement.full_clean()


@pytest.mark.parametrize(
    ("movement_type", "source", "destination"),
    [
        (StockMovement.MovementType.RECEIPT, True, False),
        (StockMovement.MovementType.ISSUE, False, True),
        (StockMovement.MovementType.TRANSFER, True, False),
    ],
)
def test_line_structure_is_validated(
    movement_type, source, destination, inventory_product, inventory_warehouse
):
    movement = StockMovement.objects.create(movement_type=movement_type)
    line = line_for(
        movement,
        inventory_product,
        source_warehouse=inventory_warehouse if source else None,
        destination_warehouse=inventory_warehouse if destination else None,
    )
    with pytest.raises(ValidationError):
        line.full_clean()


def test_transfer_rejects_same_place(inventory_product, inventory_warehouse, inventory_location):
    movement = StockMovement.objects.create(movement_type=StockMovement.MovementType.TRANSFER)
    line = line_for(
        movement,
        inventory_product,
        source_warehouse=inventory_warehouse,
        source_location=inventory_location,
        destination_warehouse=inventory_warehouse,
        destination_location=inventory_location,
    )
    with pytest.raises(ValidationError, match="iguales"):
        line.full_clean()


def test_non_decimal_unit_rejects_fraction(inventory_product, inventory_warehouse):
    movement = StockMovement.objects.create(movement_type=StockMovement.MovementType.RECEIPT)
    line = line_for(
        movement,
        inventory_product,
        quantity=Decimal("1.5"),
        destination_warehouse=inventory_warehouse,
    )
    with pytest.raises(ValidationError, match="fraccionarias"):
        line.full_clean()


@pytest.mark.parametrize("tracking", [Product.TrackingMode.BATCH, Product.TrackingMode.SERIAL])
def test_tracked_products_are_rejected(tracking, inventory_product, inventory_warehouse):
    inventory_product.tracking_mode = tracking
    inventory_product.save()
    movement = StockMovement.objects.create(movement_type=StockMovement.MovementType.RECEIPT)
    line = line_for(movement, inventory_product, destination_warehouse=inventory_warehouse)
    with pytest.raises(ValidationError, match="lote o serie"):
        line.full_clean()


def test_inactive_relations_and_wrong_location_are_rejected(
    inventory_product,
    inventory_warehouse,
    second_inventory_warehouse,
    second_inventory_location,
):
    movement = StockMovement.objects.create(movement_type=StockMovement.MovementType.RECEIPT)
    inventory_product.is_active = False
    inventory_product.save()
    line = line_for(
        movement,
        inventory_product,
        destination_warehouse=inventory_warehouse,
        destination_location=second_inventory_location,
    )
    with pytest.raises(ValidationError) as exc_info:
        line.full_clean()
    assert "product" in exc_info.value.message_dict
    assert "destination_location" in exc_info.value.message_dict

    inventory_product.is_active = True
    inventory_product.save()
    inventory_warehouse.is_active = False
    inventory_warehouse.save()
    with pytest.raises(ValidationError, match="activo"):
        line.full_clean()


def test_inactive_location_is_rejected(inventory_product, inventory_warehouse, inventory_location):
    inventory_location.is_active = False
    inventory_location.save()
    movement = StockMovement.objects.create(movement_type=StockMovement.MovementType.RECEIPT)
    line = line_for(
        movement,
        inventory_product,
        destination_warehouse=inventory_warehouse,
        destination_location=inventory_location,
    )
    with pytest.raises(ValidationError, match="activa"):
        line.full_clean()


def test_line_constraints_reject_nonpositive_and_duplicates(
    movement_factory, inventory_product, inventory_warehouse
):
    movement = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        StockMovementLine.objects.create(
            movement=movement,
            line_number=2,
            product=inventory_product,
            quantity=1,
            destination_warehouse=inventory_warehouse,
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        StockMovementLine.objects.create(
            movement=movement,
            line_number=3,
            product=inventory_product,
            quantity=0,
            destination_warehouse=inventory_warehouse,
        )


def test_balance_constraints_manager_and_location_validation(
    inventory_product,
    inventory_warehouse,
    inventory_location,
    second_inventory_location,
):
    balance = StockBalance.objects.create(
        product=inventory_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
        physical_quantity=10,
        reserved_quantity=2,
        blocked_quantity=3,
    )
    assert balance.available_quantity == 5
    assert list(StockBalance.objects.available()) == [balance]
    assert StockBalance.objects.for_product(inventory_product).get() == balance
    assert StockBalance.objects.for_warehouse(inventory_warehouse).get() == balance
    assert StockBalance.objects.for_location(inventory_location).get() == balance

    invalid = StockBalance(
        product=inventory_product,
        warehouse=inventory_warehouse,
        location=second_inventory_location,
    )
    with pytest.raises(ValidationError, match="no pertenece"):
        invalid.full_clean()


def test_balance_unique_null_and_quantity_constraints(inventory_product, inventory_warehouse):
    StockBalance.objects.create(product=inventory_product, warehouse=inventory_warehouse)
    with pytest.raises(IntegrityError), transaction.atomic():
        StockBalance.objects.create(product=inventory_product, warehouse=inventory_warehouse)
    with pytest.raises(IntegrityError), transaction.atomic():
        StockBalance.objects.create(
            product=inventory_product,
            warehouse=Warehouse.objects.create(
                code="NEG", name="Negativo", warehouse_kind=Warehouse.WarehouseKind.OTHER
            ),
            physical_quantity=-1,
        )


def test_reserved_and_blocked_cannot_exceed_physical(inventory_product, inventory_warehouse):
    balance = StockBalance(
        product=inventory_product,
        warehouse=inventory_warehouse,
        physical_quantity=5,
        reserved_quantity=3,
        blocked_quantity=3,
    )
    with pytest.raises(ValidationError, match="superan"):
        balance.full_clean()


def test_balance_and_ledger_are_not_user_editable(
    inventory_product, inventory_warehouse, inventory_actor, movement_factory
):
    balance = StockBalance.objects.create(
        product=inventory_product, warehouse=inventory_warehouse, physical_quantity=1
    )
    balance.physical_quantity = 2
    with pytest.raises(ValidationError, match="motor"):
        balance.save()
    with pytest.raises(ValidationError, match="eliminarse"):
        balance.delete()

    movement = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    line = movement.lines.get()
    entry = StockLedgerEntry(
        effective_at=timezone.now(),
        movement=movement,
        movement_line=line,
        entry_side=StockLedgerEntry.EntrySide.DESTINATION,
        product=inventory_product,
        warehouse=inventory_warehouse,
        quantity_delta=1,
        balance_after=1,
        actor=inventory_actor,
    )
    with pytest.raises(ValidationError, match="motor"):
        entry.save()
    entry._inventory_service_write = True
    entry.save()
    with pytest.raises(ValidationError, match="inmutable"):
        entry.save()
    with pytest.raises(ValidationError, match="inmutable"):
        StockLedgerEntry.objects.filter(pk=entry.pk).update(balance_after=9)
    with pytest.raises(ValidationError, match="inmutable"):
        StockLedgerEntry.objects.filter(pk=entry.pk).delete()


def test_posted_movement_and_lines_are_immutable(movement_factory, inventory_warehouse):
    movement = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    line = movement.lines.get()
    StockMovement.objects.filter(pk=movement.pk).update(status=StockMovement.Status.POSTED)
    movement.refresh_from_db()
    movement.notes = "Cambio indebido"
    with pytest.raises(ValidationError, match="inmutables"):
        movement.save()
    line.notes = "Cambio indebido"
    with pytest.raises(ValidationError, match="inmutables"):
        line.save()
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        StockMovement.objects.filter(pk=movement.pk).delete()
