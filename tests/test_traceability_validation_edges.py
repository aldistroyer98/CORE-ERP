from datetime import timedelta
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import CommandError, call_command
from django.utils import timezone

from apps.catalog.models import Product
from apps.inventory.models import (
    StockBalance,
    StockLedgerEntry,
    StockMovement,
    StockMovementLine,
)
from apps.inventory.services import (
    _validate_lines,
    post_quality_change_movement,
    post_stock_movement,
    reverse_stock_movement,
    save_stock_movement_draft,
)
from apps.traceability.models import Batch, QualityInspection, QualityStatus, SerialNumber
from apps.traceability.services import (
    post_quality_inspection,
    reverse_quality_inspection,
    save_quality_inspection_draft,
    suggest_fefo_allocation,
)

pytestmark = pytest.mark.django_db


def assert_clean_error(instance, field):
    with pytest.raises(ValidationError) as exc_info:
        instance.clean()
    assert field in exc_info.value.message_dict


def test_stock_movement_line_traceability_and_quality_edge_matrix(
    inventory_actor,
    inventory_product,
    batch_product,
    serial_product,
    active_batch,
    active_serial,
    inventory_warehouse,
    inventory_location,
    second_inventory_warehouse,
    second_inventory_location,
):
    direct_quality = StockMovement(
        movement_type=StockMovement.MovementType.QUALITY_CHANGE,
        reason="Cambio directo",
    )
    assert_clean_error(direct_quality, "movement_type")
    published_draft = StockMovement(
        movement_type=StockMovement.MovementType.RECEIPT,
        posted_at=timezone.now(),
    )
    assert_clean_error(published_draft, "status")

    receipt = StockMovement(movement_type=StockMovement.MovementType.RECEIPT)
    none_with_trace = StockMovementLine(
        movement=receipt,
        line_number=1,
        product=inventory_product,
        batch=active_batch,
        quantity=Decimal("1"),
        destination_warehouse=inventory_warehouse,
        destination_quality_status=QualityStatus.QUARANTINE,
    )
    assert_clean_error(none_with_trace, "product")

    other_batch_product = Product.objects.create(
        code="BAT-EDGE",
        name="Otro producto por lote",
        product_type=Product.ProductType.CONSUMABLE,
        category=batch_product.category,
        stock_uom=batch_product.stock_uom,
        tracking_mode=Product.TrackingMode.BATCH,
        requires_expiry_control=True,
    )
    other_batch = Batch.objects.create(
        product=other_batch_product,
        code="LOT-EDGE",
        expiry_date=timezone.localdate() + timedelta(days=30),
    )
    wrong_batch = StockMovementLine(
        movement=receipt,
        line_number=2,
        product=batch_product,
        batch=other_batch,
        quantity=Decimal("1"),
        destination_warehouse=inventory_warehouse,
        destination_quality_status=QualityStatus.QUARANTINE,
    )
    assert_clean_error(wrong_batch, "batch")
    Batch.objects.filter(pk=active_batch.pk).update(is_active=False)
    active_batch.refresh_from_db()
    inactive_batch = StockMovementLine(
        movement=receipt,
        line_number=3,
        product=batch_product,
        batch=active_batch,
        quantity=Decimal("1"),
        destination_warehouse=inventory_warehouse,
        destination_quality_status=QualityStatus.QUARANTINE,
    )
    assert_clean_error(inactive_batch, "batch")
    Batch.objects.filter(pk=active_batch.pk).update(is_active=True)
    active_batch.refresh_from_db()

    other_serial_product = Product.objects.create(
        code="SER-EDGE",
        name="Otro producto serial",
        product_type=Product.ProductType.MEDICAL_EQUIPMENT,
        category=serial_product.category,
        stock_uom=serial_product.stock_uom,
        tracking_mode=Product.TrackingMode.SERIAL,
    )
    other_serial = SerialNumber.objects.create(
        product=other_serial_product,
        serial_number="SN-EDGE",
    )
    wrong_serial = StockMovementLine(
        movement=receipt,
        line_number=4,
        product=serial_product,
        serial_number=other_serial,
        quantity=Decimal("1"),
        destination_warehouse=inventory_warehouse,
        destination_quality_status=QualityStatus.QUARANTINE,
    )
    assert_clean_error(wrong_serial, "serial_number")
    SerialNumber.objects.filter(pk=active_serial.pk).update(is_active=False)
    active_serial.refresh_from_db()
    inactive_serial = StockMovementLine(
        movement=receipt,
        line_number=5,
        product=serial_product,
        serial_number=active_serial,
        quantity=Decimal("1"),
        destination_warehouse=inventory_warehouse,
        destination_quality_status=QualityStatus.QUARANTINE,
    )
    assert_clean_error(inactive_serial, "serial_number")
    SerialNumber.objects.filter(pk=active_serial.pk).update(is_active=True)

    transfer = StockMovement(movement_type=StockMovement.MovementType.TRANSFER)
    changed_quality = StockMovementLine(
        movement=transfer,
        line_number=1,
        product=batch_product,
        batch=active_batch,
        quantity=Decimal("1"),
        source_warehouse=inventory_warehouse,
        source_location=inventory_location,
        source_quality_status=QualityStatus.RELEASED,
        destination_warehouse=second_inventory_warehouse,
        destination_location=second_inventory_location,
        destination_quality_status=QualityStatus.QUARANTINE,
    )
    assert_clean_error(changed_quality, "destination_quality_status")
    Batch.objects.filter(pk=active_batch.pk).update(
        expiry_date=timezone.localdate() - timedelta(days=1)
    )
    active_batch.refresh_from_db()
    expired_transfer = StockMovementLine(
        movement=transfer,
        line_number=2,
        product=batch_product,
        batch=active_batch,
        quantity=Decimal("1"),
        source_warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.RELEASED,
        destination_warehouse=second_inventory_warehouse,
        destination_quality_status=QualityStatus.RELEASED,
    )
    assert_clean_error(expired_transfer, "batch")

    quality = StockMovement(
        movement_type=StockMovement.MovementType.QUALITY_CHANGE,
        reason="Control de calidad",
    )
    quality._service_quality_change = True
    quality_missing_destination = StockMovementLine(
        movement=quality,
        line_number=1,
        product=batch_product,
        batch=active_batch,
        quantity=Decimal("1"),
        source_warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        destination_quality_status=QualityStatus.RELEASED,
    )
    assert_clean_error(quality_missing_destination, "movement")
    quality_wrong_place = StockMovementLine(
        movement=quality,
        line_number=2,
        product=batch_product,
        batch=active_batch,
        quantity=Decimal("1"),
        source_warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        destination_warehouse=second_inventory_warehouse,
        destination_quality_status=QualityStatus.RELEASED,
    )
    assert_clean_error(quality_wrong_place, "movement")
    quality_same_status = StockMovementLine(
        movement=quality,
        line_number=3,
        product=batch_product,
        batch=active_batch,
        quantity=Decimal("1"),
        source_warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        destination_warehouse=inventory_warehouse,
        destination_quality_status=QualityStatus.QUARANTINE,
    )
    assert_clean_error(quality_same_status, "destination_quality_status")

    persisted = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.RECEIPT,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    persisted_line = StockMovementLine.objects.create(
        movement=persisted,
        line_number=1,
        product=inventory_product,
        quantity=Decimal("1"),
        destination_warehouse=inventory_warehouse,
        destination_quality_status=QualityStatus.RELEASED,
    )
    StockMovement.objects.filter(pk=persisted.pk).update(status=StockMovement.Status.POSTED)
    persisted.refresh_from_db()
    with pytest.raises(ValidationError, match="inmutables"):
        persisted_line.save()
    with pytest.raises(ValidationError, match="inmutables"):
        persisted_line.delete()
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        persisted.delete()


def test_balance_querysets_allocatable_and_validation_edge_matrix(
    inventory_product,
    batch_product,
    serial_product,
    active_batch,
    active_serial,
    inventory_warehouse,
    inventory_location,
    second_inventory_warehouse,
    second_inventory_location,
):
    released = StockBalance.objects.create(
        product=batch_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
        batch=active_batch,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=2,
    )
    quarantined = StockBalance.objects.create(
        product=batch_product,
        warehouse=second_inventory_warehouse,
        location=second_inventory_location,
        batch=active_batch,
        quality_status=QualityStatus.QUARANTINE,
        physical_quantity=1,
        blocked_quantity=1,
    )
    serial_balance = StockBalance.objects.create(
        product=serial_product,
        warehouse=inventory_warehouse,
        serial_number=active_serial,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=1,
    )
    assert list(StockBalance.objects.released()) == [released, serial_balance]
    assert list(StockBalance.objects.quarantined()) == [quarantined]
    assert list(StockBalance.objects.blocked()) == [quarantined]
    assert list(StockBalance.objects.for_batch(active_batch)) == [released, quarantined]
    assert list(StockBalance.objects.for_serial(active_serial)) == [serial_balance]

    Batch.objects.filter(pk=active_batch.pk).update(
        expiry_date=timezone.localdate() - timedelta(days=1)
    )
    active_batch.refresh_from_db()
    assert set(StockBalance.objects.expired()) == {released, quarantined}
    assert released.allocatable_quantity == 0
    SerialNumber.objects.filter(pk=active_serial.pk).update(is_active=False)
    active_serial.refresh_from_db()
    assert serial_balance.allocatable_quantity == 0

    invalid_balances = (
        (
            StockBalance(
                product=inventory_product,
                warehouse=inventory_warehouse,
                batch=active_batch,
                quality_status=QualityStatus.RELEASED,
            ),
            "product",
        ),
        (
            StockBalance(
                product=batch_product,
                warehouse=inventory_warehouse,
                quality_status=QualityStatus.RELEASED,
            ),
            "batch",
        ),
        (
            StockBalance(
                product=batch_product,
                warehouse=inventory_warehouse,
                batch=Batch.objects.create(
                    product=Product.objects.create(
                        code="BAT-BAL",
                        name="Producto lote para saldo",
                        product_type=Product.ProductType.CONSUMABLE,
                        category=batch_product.category,
                        stock_uom=batch_product.stock_uom,
                        tracking_mode=Product.TrackingMode.BATCH,
                        requires_expiry_control=True,
                    ),
                    code="LOT-BAL",
                    expiry_date=timezone.localdate() + timedelta(days=10),
                ),
                quality_status=QualityStatus.RELEASED,
            ),
            "batch",
        ),
        (
            StockBalance(
                product=serial_product,
                warehouse=inventory_warehouse,
                quality_status=QualityStatus.RELEASED,
            ),
            "serial_number",
        ),
        (
            StockBalance(
                product=inventory_product,
                warehouse=inventory_warehouse,
                location=second_inventory_location,
                quality_status=QualityStatus.RELEASED,
            ),
            "location",
        ),
        (
            StockBalance(
                product=inventory_product,
                warehouse=inventory_warehouse,
                quality_status=QualityStatus.OBSERVED,
                physical_quantity=1,
                blocked_quantity=0,
            ),
            "blocked_quantity",
        ),
    )
    for balance, field in invalid_balances:
        assert_clean_error(balance, field)


def test_ledger_traceability_validation_edge_matrix(
    inventory_product,
    batch_product,
    serial_product,
    active_batch,
    inventory_warehouse,
    second_inventory_location,
):
    movement = StockMovement.objects.create(movement_type=StockMovement.MovementType.RECEIPT)
    movement_line = StockMovementLine.objects.create(
        movement=movement,
        line_number=1,
        product=inventory_product,
        quantity=Decimal("1"),
        destination_warehouse=inventory_warehouse,
        destination_quality_status=QualityStatus.RELEASED,
    )

    def ledger(**overrides):
        values = {
            "effective_at": timezone.now(),
            "movement": movement,
            "movement_line": movement_line,
            "entry_side": StockLedgerEntry.EntrySide.DESTINATION,
            "product": inventory_product,
            "quality_status": QualityStatus.RELEASED,
            "warehouse": inventory_warehouse,
            "quantity_delta": 1,
            "balance_after": 1,
        }
        values.update(overrides)
        return StockLedgerEntry(**values)

    assert_clean_error(ledger(batch=active_batch), "product")
    assert_clean_error(ledger(product=batch_product), "batch")
    assert_clean_error(ledger(product=serial_product), "serial_number")
    assert_clean_error(ledger(location=second_inventory_location), "location")


def test_integrity_command_detects_traceability_quality_and_history_corruption(
    inventory_actor,
    inventory_product,
    batch_product,
    serial_product,
    active_batch,
    active_serial,
    inventory_warehouse,
    second_inventory_warehouse,
):
    invalid_balance = StockBalance.objects.create(
        product=inventory_product,
        warehouse=inventory_warehouse,
        batch=active_batch,
        quality_status="UNKNOWN",
        physical_quantity=1,
        blocked_quantity=1,
    )
    StockBalance.objects.create(
        product=serial_product,
        warehouse=inventory_warehouse,
        serial_number=active_serial,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=1,
    )
    StockBalance.objects.create(
        product=serial_product,
        warehouse=second_inventory_warehouse,
        serial_number=active_serial,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=1,
    )

    draft = StockMovement.objects.create(movement_type=StockMovement.MovementType.RECEIPT)
    invalid_line = StockMovementLine.objects.create(
        movement=draft,
        line_number=1,
        product=inventory_product,
        batch=active_batch,
        quantity=Decimal("1"),
        destination_warehouse=inventory_warehouse,
        destination_quality_status=QualityStatus.RELEASED,
    )
    StockLedgerEntry.objects.bulk_create(
        [
            StockLedgerEntry(
                effective_at=timezone.now(),
                movement=draft,
                movement_line=invalid_line,
                entry_side=StockLedgerEntry.EntrySide.DESTINATION,
                product=inventory_product,
                batch=active_batch,
                quality_status=QualityStatus.RELEASED,
                warehouse=second_inventory_warehouse,
                quantity_delta=1,
                balance_after=1,
                actor=inventory_actor,
            )
        ]
    )
    posted_without_ledger = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.RECEIPT
    )
    StockMovement.objects.filter(pk=posted_without_ledger.pk).update(
        status=StockMovement.Status.POSTED
    )
    reversed_without_reversal = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.RECEIPT
    )
    StockMovement.objects.filter(pk=reversed_without_reversal.pk).update(
        status=StockMovement.Status.REVERSED
    )
    StockMovement.objects.create(
        movement_type=StockMovement.MovementType.QUALITY_CHANGE,
        reason="Sin inspección",
    )
    inspection = QualityInspection.objects.create(
        batch=active_batch,
        warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.RELEASE,
        quantity=Decimal("1"),
        reason="Sin movimiento",
    )
    QualityInspection.objects.filter(pk=inspection.pk).update(
        status=QualityInspection.Status.POSTED
    )

    stderr = StringIO()
    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_inventory_integrity", stderr=stderr)
    report = stderr.getvalue()
    assert "identidad trazable inválida" in report
    assert "estado de calidad inválido" in report
    assert "Series con existencia total mayor que uno" in report
    assert "Borradores con entradas de kardex" in report
    assert "Movimientos publicados sin kardex" in report
    assert "Movimientos revertidos sin reversión" in report
    assert "Cambios de calidad sin inspección" in report
    assert "Inspecciones publicadas sin movimiento" in report
    assert invalid_balance.pk


def test_traceability_model_inactive_expired_identity_and_delete_edges(
    batch_product,
    serial_product,
    active_batch,
    active_serial,
    inventory_warehouse,
):
    missing_expiry = Batch(product=batch_product, code="SIN-VENCIMIENTO")
    assert_clean_error(missing_expiry, "expiry_date")
    disposable_batch = Batch.objects.create(
        product=batch_product,
        code="ELIMINABLE",
        expiry_date=timezone.localdate() + timedelta(days=10),
    )
    disposable_batch.delete()

    second_batch_product = Product.objects.create(
        code="BAT-IDENTITY",
        name="Producto lote identidad",
        product_type=Product.ProductType.CONSUMABLE,
        category=batch_product.category,
        stock_uom=batch_product.stock_uom,
        tracking_mode=Product.TrackingMode.BATCH,
        requires_expiry_control=True,
    )
    StockBalance.objects.create(
        product=batch_product,
        warehouse=inventory_warehouse,
        batch=active_batch,
        quality_status=QualityStatus.RELEASED,
    )
    active_batch.product = second_batch_product
    assert_clean_error(active_batch, "product")

    disposable_serial = SerialNumber.objects.create(
        product=serial_product,
        serial_number="SN-ELIMINABLE",
    )
    disposable_serial.save()
    disposable_serial.delete()
    second_serial_product = Product.objects.create(
        code="SER-IDENTITY",
        name="Producto serie identidad",
        product_type=Product.ProductType.MEDICAL_EQUIPMENT,
        category=serial_product.category,
        stock_uom=serial_product.stock_uom,
        tracking_mode=Product.TrackingMode.SERIAL,
    )
    StockBalance.objects.create(
        product=serial_product,
        warehouse=inventory_warehouse,
        serial_number=active_serial,
        quality_status=QualityStatus.RELEASED,
    )
    active_serial.product = second_serial_product
    assert_clean_error(active_serial, "product")

    SerialNumber.objects.filter(pk=active_serial.pk).update(is_active=False)
    active_serial.refresh_from_db()
    inactive_release = QualityInspection(
        serial_number=active_serial,
        warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.RELEASE,
        quantity=Decimal("1"),
        reason="Liberación inválida",
    )
    assert_clean_error(inactive_release, "decision")

    Batch.objects.filter(pk=active_batch.pk).update(
        expiry_date=timezone.localdate() - timedelta(days=1)
    )
    active_batch.refresh_from_db()
    expired_release = QualityInspection(
        batch=active_batch,
        warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.RELEASE,
        quantity=Decimal("1"),
        reason="Liberación vencida",
    )
    assert_clean_error(expired_release, "decision")
    nonpositive = QualityInspection(
        batch=active_batch,
        warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.MARK_EXPIRED,
        quantity=Decimal("0"),
        reason="Cantidad inválida",
    )
    assert_clean_error(nonpositive, "quantity")

    draft = QualityInspection.objects.create(
        batch=active_batch,
        warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.MARK_EXPIRED,
        quantity=Decimal("1"),
        reason="Borrador eliminable",
    )
    QualityInspection.objects.filter(pk=draft.pk).delete()


def test_traceability_service_rejection_and_fefo_edges(
    inventory_actor,
    batch_product,
    active_batch,
    inventory_warehouse,
    second_inventory_location,
):
    inspection = QualityInspection.objects.create(
        batch=active_batch,
        warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.RELEASE,
        quantity=Decimal("1"),
        reason="Control",
    )
    with pytest.raises(PermissionDenied, match="usuario activo"):
        post_quality_inspection(inspection, None)

    QualityInspection.objects.filter(pk=inspection.pk).update(
        status=QualityInspection.Status.REVERSED
    )
    inspection.refresh_from_db()
    with pytest.raises(ValidationError, match="revertida"):
        post_quality_inspection(inspection, inventory_actor)
    with pytest.raises(ValidationError, match="publicadas"):
        save_quality_inspection_draft(
            form=SimpleNamespace(instance=inspection),
            actor=inventory_actor,
        )

    generated = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.QUALITY_CHANGE,
        reason="Movimiento asociado",
    )
    posted = QualityInspection.objects.create(
        batch=active_batch,
        warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.RELEASE,
        quantity=Decimal("1"),
        reason="Publicada",
        generated_movement=generated,
    )
    QualityInspection.objects.filter(pk=posted.pk).update(status=QualityInspection.Status.POSTED)
    with pytest.raises(ValidationError, match="motivo"):
        reverse_quality_inspection(posted, inventory_actor, " ")
    with pytest.raises(ValidationError, match="ubicación"):
        suggest_fefo_allocation(
            product=batch_product,
            quantity=1,
            warehouse=inventory_warehouse,
            location=second_inventory_location,
        )


def test_inventory_service_authorization_internal_type_and_draft_edges(
    django_user_model,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
):
    quality = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.QUALITY_CHANGE,
        reason="Cambio directo",
    )
    with pytest.raises(ValidationError, match="servicio de calidad"):
        post_stock_movement(quality, inventory_actor)
    with pytest.raises(ValidationError, match="al menos una línea"):
        post_quality_change_movement(quality, inventory_actor)

    quality_reversal = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.REVERSAL,
        reverses=quality,
        reason="Reversión directa",
    )
    with pytest.raises(ValidationError, match="servicio de calidad"):
        post_stock_movement(quality_reversal, inventory_actor)

    limited = django_user_model.objects.create_user(username="inventory-limited")
    limited.user_permissions.add(
        Permission.objects.get(codename="post_stock_movement"),
        Permission.objects.get(codename="create_stock_movement"),
    )
    adjustment = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.ADJUSTMENT_IN,
        reason="Ajuste restringido",
    )
    with pytest.raises(PermissionDenied, match="ajustes"):
        post_stock_movement(adjustment, limited)

    normal_original = StockMovement.objects.create(movement_type=StockMovement.MovementType.RECEIPT)
    manual_reversal = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.REVERSAL,
        reverses=normal_original,
        reason="Manual",
    )
    reverse_line = StockMovementLine.objects.create(
        movement=manual_reversal,
        line_number=1,
        product=inventory_product,
        quantity=Decimal("1"),
        source_warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.RELEASED,
    )
    with pytest.raises(ValidationError, match="servicio"):
        _validate_lines(
            manual_reversal,
            [reverse_line],
            allow_reversal=False,
            allow_quality_change=False,
        )
    with pytest.raises(ValidationError, match="servicio de calidad"):
        _validate_lines(
            quality,
            [reverse_line],
            allow_reversal=False,
            allow_quality_change=False,
        )

    class DraftForm:
        _meta = SimpleNamespace(fields=[])

        def __init__(self, instance):
            self.instance = instance
            self.cleaned_data = {}

        def save(self, commit=False):
            return self.instance

    class DraftFormset:
        deleted_objects = []

        def save(self, commit=False):
            return []

    with pytest.raises(PermissionDenied, match="ajustes"):
        save_stock_movement_draft(
            form=DraftForm(
                StockMovement(
                    movement_type=StockMovement.MovementType.ADJUSTMENT_IN,
                    reason="Ajuste",
                )
            ),
            formset=DraftFormset(),
            actor=limited,
        )
    with pytest.raises(ValidationError, match="manualmente"):
        save_stock_movement_draft(
            form=DraftForm(
                StockMovement(
                    movement_type=StockMovement.MovementType.QUALITY_CHANGE,
                    reason="Calidad",
                )
            ),
            formset=DraftFormset(),
            actor=inventory_actor,
        )

    draft = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.RECEIPT,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    deleted_line = StockMovementLine.objects.create(
        movement=draft,
        line_number=1,
        product=inventory_product,
        quantity=Decimal("1"),
        destination_warehouse=inventory_warehouse,
        destination_quality_status=QualityStatus.RELEASED,
    )
    deleting_formset = DraftFormset()
    deleting_formset.deleted_objects = [deleted_line]
    save_stock_movement_draft(
        form=DraftForm(draft),
        formset=deleting_formset,
        actor=inventory_actor,
    )
    assert draft.lines.count() == 0
    with pytest.raises(ValidationError, match="publicado"):
        reverse_stock_movement(draft, inventory_actor, "No publicado")
