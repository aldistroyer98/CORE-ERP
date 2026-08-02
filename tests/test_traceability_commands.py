from datetime import timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from apps.audit.models import TraceabilityAuditEvent
from apps.inventory.models import StockBalance, StockMovement, StockMovementLine
from apps.inventory.services import post_stock_movement
from apps.traceability.models import Batch, QualityInspection, QualityStatus

pytestmark = pytest.mark.django_db


def traced_movement(
    movement_type,
    *,
    actor,
    product,
    quantity,
    identity,
    destination,
    destination_quality,
    reason,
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
        quantity=Decimal(quantity),
        destination_warehouse=destination,
        destination_quality_status=destination_quality,
    )
    return movement


def seed_released_batch(
    *, inventory_actor, batch_product, active_batch, inventory_warehouse, quantity="5"
):
    movement = traced_movement(
        StockMovement.MovementType.ADJUSTMENT_IN,
        actor=inventory_actor,
        product=batch_product,
        quantity=quantity,
        identity=active_batch,
        destination=inventory_warehouse,
        destination_quality=QualityStatus.RELEASED,
        reason="Saldo para vencimiento",
    )
    post_stock_movement(movement, inventory_actor)
    active_batch.expiry_date = timezone.localdate() - timedelta(days=1)
    active_batch.save()
    return movement


def test_expiry_command_dry_run_is_read_only_and_product_filter_works(
    inventory_actor, batch_product, active_batch, inventory_warehouse
):
    seed_released_batch(
        inventory_actor=inventory_actor,
        batch_product=batch_product,
        active_batch=active_batch,
        inventory_warehouse=inventory_warehouse,
    )
    before = {
        "movements": StockMovement.objects.count(),
        "inspections": QualityInspection.objects.count(),
        "audit": TraceabilityAuditEvent.objects.count(),
    }
    output = StringIO()
    call_command(
        "process_expired_batches",
        product=batch_product.code,
        stdout=output,
    )
    assert active_batch.code in output.getvalue()
    assert "modo lectura" in output.getvalue()
    assert before == {
        "movements": StockMovement.objects.count(),
        "inspections": QualityInspection.objects.count(),
        "audit": TraceabilityAuditEvent.objects.count(),
    }
    with pytest.raises(CommandError, match="No existe el producto"):
        call_command("process_expired_batches", product="NO-EXISTE")


def test_expiry_command_apply_requires_actor_permission_and_is_idempotent(
    django_user_model,
    inventory_actor,
    batch_product,
    active_batch,
    inventory_warehouse,
):
    seed_released_batch(
        inventory_actor=inventory_actor,
        batch_product=batch_product,
        active_batch=active_batch,
        inventory_warehouse=inventory_warehouse,
    )
    with pytest.raises(CommandError, match="--actor"):
        call_command("process_expired_batches", apply=True)
    user = django_user_model.objects.create_user(username="expiry-no-permission")
    with pytest.raises(CommandError, match="permiso"):
        call_command("process_expired_batches", apply=True, actor=user.username)

    output = StringIO()
    call_command(
        "process_expired_batches",
        apply=True,
        actor=inventory_actor.username,
        product=batch_product.code,
        stdout=output,
    )
    assert "1 saldo" in output.getvalue()
    released = StockBalance.objects.get(batch=active_batch, quality_status=QualityStatus.RELEASED)
    expired = StockBalance.objects.get(batch=active_batch, quality_status=QualityStatus.EXPIRED)
    assert released.physical_quantity == 0
    assert expired.physical_quantity == 5
    assert expired.blocked_quantity == 5
    assert (
        QualityInspection.objects.filter(
            batch=active_batch,
            decision=QualityInspection.Decision.MARK_EXPIRED,
            status=QualityInspection.Status.POSTED,
        ).count()
        == 1
    )
    assert TraceabilityAuditEvent.objects.filter(
        event_type=TraceabilityAuditEvent.EventType.EXPIRY_PROCESS_COMPLETED
    ).exists()
    movement_count = StockMovement.objects.count()
    second = StringIO()
    call_command(
        "process_expired_batches",
        apply=True,
        actor=inventory_actor.username,
        stdout=second,
    )
    assert "0 saldo" in second.getvalue()
    assert StockMovement.objects.count() == movement_count
    assert (
        sum(
            StockBalance.objects.filter(batch=active_batch).values_list(
                "physical_quantity", flat=True
            ),
            Decimal("0"),
        )
        == 5
    )


def test_integrity_command_supports_traceability_filters(
    inventory_actor, batch_product, active_batch, inventory_warehouse
):
    seed_released_batch(
        inventory_actor=inventory_actor,
        batch_product=batch_product,
        active_batch=active_batch,
        inventory_warehouse=inventory_warehouse,
    )
    output = StringIO()
    call_command(
        "verify_inventory_integrity",
        product=batch_product.code,
        batch=active_batch.code,
        stdout=output,
    )
    assert "Integridad de inventario correcta" in output.getvalue()
    assert f"lote {active_batch.code}" in output.getvalue()
    with pytest.raises(CommandError, match="no pueden utilizarse"):
        call_command(
            "verify_inventory_integrity",
            product=batch_product.code,
            batch=active_batch.code,
            serial="CUALQUIERA",
        )
