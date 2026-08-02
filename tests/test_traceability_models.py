from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.catalog.models import Product, UnitOfMeasure
from apps.inventory.models import StockBalance, StockMovement, StockMovementLine
from apps.traceability.models import Batch, QualityInspection, QualityStatus, SerialNumber

pytestmark = pytest.mark.django_db


def test_batch_normalization_dates_queries_and_expiry_suggestion(batch_product):
    batch_product.shelf_life_days = 30
    batch_product.save()
    today = timezone.localdate()
    batch = Batch(
        product=batch_product,
        code="  lot  01 ",
        manufacturing_date=today,
        supplier_reference=" ref   externa ",
    )
    batch.full_clean()
    batch.save()

    assert batch.code == "LOT_01"
    assert batch.expiry_date == today + timedelta(days=30)
    assert batch.display_id == f"LOT-{batch.pk:08d}"
    assert batch.days_until_expiry == 30
    assert batch.is_expiring_soon is True
    assert list(Batch.objects.active().expiring_within(30)) == [batch]
    assert list(Batch.objects.fefo_ordered()) == [batch]
    with pytest.raises(ValueError, match="no negativo"):
        Batch.objects.expiring_within(-1)

    expired = Batch.objects.create(
        product=batch_product,
        code="VENCIDO",
        manufacturing_date=today - timedelta(days=20),
        expiry_date=today - timedelta(days=1),
    )
    assert expired.is_expired is True
    assert expired.days_until_expiry == -1
    assert expired.is_expiring_soon is False
    assert list(Batch.objects.expired()) == [expired]


def test_batch_validation_uniqueness_identity_and_deletion_guards(
    batch_product, inventory_product, inventory_warehouse
):
    today = timezone.localdate()
    invalid = Batch(product=inventory_product, code="X")
    with pytest.raises(ValidationError, match="trazabilidad por lote"):
        invalid.full_clean()
    invalid = Batch(
        product=batch_product,
        code="X",
        manufacturing_date=today + timedelta(days=1),
        expiry_date=today - timedelta(days=1),
    )
    with pytest.raises(ValidationError) as exc_info:
        invalid.full_clean()
    assert {"manufacturing_date", "expiry_date"}.issubset(exc_info.value.message_dict)

    batch = Batch.objects.create(
        product=batch_product,
        code="CASE",
        expiry_date=today + timedelta(days=10),
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        Batch.objects.create(
            product=batch_product,
            code="case",
            expiry_date=today + timedelta(days=20),
        )
    StockBalance.objects.create(
        product=batch_product,
        warehouse=inventory_warehouse,
        batch=batch,
        quality_status=QualityStatus.QUARANTINE,
        physical_quantity=2,
        blocked_quantity=2,
    )
    batch.code = "CAMBIO"
    with pytest.raises(ValidationError, match="código no puede cambiar"):
        batch.full_clean()
    batch.refresh_from_db()
    batch.is_active = False
    with pytest.raises(ValidationError, match="existencia física"):
        batch.full_clean()
    with pytest.raises(ValidationError, match="historial"):
        batch.delete()


def test_serial_normalization_validation_properties_and_guards(
    serial_product, inventory_product, inventory_warehouse, inventory_location
):
    serial = SerialNumber(product=serial_product, serial_number=" sn   001 ")
    serial.full_clean()
    serial.save()
    assert serial.serial_number == "SN 001"
    assert serial.display_id == f"SER-{serial.pk:08d}"
    assert serial.has_stock is False
    assert serial.current_balance is None
    assert serial.current_location is None
    assert serial.current_warehouse is None
    assert serial.current_quality_status is None
    assert serial.last_movement is None
    assert list(serial.history) == []

    invalid = SerialNumber(product=inventory_product, serial_number="WRONG")
    with pytest.raises(ValidationError, match="trazabilidad por número de serie"):
        invalid.full_clean()
    invalid = SerialNumber(
        product=serial_product,
        serial_number="FUTURE",
        manufacturing_date=timezone.localdate() + timedelta(days=1),
    )
    with pytest.raises(ValidationError, match="futuro"):
        invalid.full_clean()
    with pytest.raises(IntegrityError), transaction.atomic():
        SerialNumber.objects.create(product=serial_product, serial_number="sn 001")

    balance = StockBalance.objects.create(
        product=serial_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
        serial_number=serial,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=1,
    )
    assert serial.has_stock is True
    assert serial.current_balance == balance
    assert serial.current_location == inventory_location
    assert serial.current_warehouse == inventory_warehouse
    assert serial.current_quality_status == QualityStatus.RELEASED
    assert list(SerialNumber.objects.with_stock()) == [serial]
    serial.serial_number = "CHANGED"
    with pytest.raises(ValidationError, match="número de serie no puede cambiar"):
        serial.full_clean()
    serial.refresh_from_db()
    serial.is_active = False
    with pytest.raises(ValidationError, match="existencia física"):
        serial.full_clean()
    with pytest.raises(ValidationError, match="historial"):
        serial.delete()


def test_product_traceability_configuration_becomes_immutable(
    batch_product, active_batch, inventory_uom
):
    batch_product.tracking_mode = Product.TrackingMode.NONE
    with pytest.raises(ValidationError, match="trazabilidad no puede cambiar"):
        batch_product.full_clean()
    batch_product.refresh_from_db()
    batch_product.requires_expiry_control = False
    with pytest.raises(ValidationError, match="desactivar el vencimiento"):
        batch_product.full_clean()

    decimal_uom = UnitOfMeasure.objects.create(
        code="DEC-T", name="Decimal", symbol="d", allows_decimal=True
    )
    batch_product.tracking_mode = Product.TrackingMode.SERIAL
    batch_product.stock_uom = decimal_uom
    with pytest.raises(ValidationError, match="no fraccionaria"):
        batch_product.full_clean()


def test_quality_inspection_validation_identifier_and_immutability(
    active_batch, active_serial, inventory_warehouse, second_inventory_location
):
    inspection = QualityInspection(
        batch=active_batch,
        warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.RELEASE,
        quantity=Decimal("2"),
        reason="Conforme",
    )
    inspection.full_clean()
    inspection.save()
    assert inspection.inspection_number == f"QI-{inspection.pk:08d}"
    assert inspection.product == active_batch.product
    assert inspection.target_quality_status == QualityStatus.RELEASED
    assert "Liberar" in str(inspection)

    both = QualityInspection(
        batch=active_batch,
        serial_number=active_serial,
        warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.RELEASE,
        quantity=1,
        reason="X",
    )
    with pytest.raises(ValidationError, match="exactamente"):
        both.full_clean()
    serial_invalid = QualityInspection(
        serial_number=active_serial,
        warehouse=inventory_warehouse,
        location=second_inventory_location,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.MOVE_TO_QUARANTINE,
        quantity=2,
        reason=" ",
    )
    with pytest.raises(ValidationError) as exc_info:
        serial_invalid.full_clean()
    assert {"quantity", "location", "decision", "reason"}.issubset(exc_info.value.message_dict)

    direct_posted = QualityInspection(
        status=QualityInspection.Status.POSTED,
        batch=active_batch,
        warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.RELEASE,
        quantity=1,
        reason="X",
    )
    with pytest.raises(ValidationError, match="servicio"):
        direct_posted.save()

    QualityInspection.objects.filter(pk=inspection.pk).update(
        status=QualityInspection.Status.POSTED
    )
    inspection.refresh_from_db()
    inspection.reason = "Cambio"
    with pytest.raises(ValidationError, match="inmutables"):
        inspection.save()
    with pytest.raises(ValidationError, match="eliminarse"):
        inspection.delete()
    with pytest.raises(ValidationError, match="eliminarse"):
        QualityInspection.objects.filter(pk=inspection.pk).delete()


def test_traceable_line_and_balance_model_rules(
    active_batch,
    active_serial,
    batch_product,
    serial_product,
    inventory_warehouse,
):
    receipt = StockMovement.objects.create(movement_type=StockMovement.MovementType.RECEIPT)
    line = StockMovementLine(
        movement=receipt,
        line_number=1,
        product=batch_product,
        batch=active_batch,
        quantity=Decimal("1"),
        destination_warehouse=inventory_warehouse,
        destination_quality_status=QualityStatus.QUARANTINE,
    )
    line.full_clean()
    wrong_serial = StockMovementLine(
        movement=receipt,
        line_number=2,
        product=serial_product,
        serial_number=active_serial,
        quantity=Decimal("2"),
        destination_warehouse=inventory_warehouse,
        destination_quality_status=QualityStatus.QUARANTINE,
    )
    with pytest.raises(ValidationError, match="cantidad uno"):
        wrong_serial.full_clean()

    invalid_balance = StockBalance(
        product=batch_product,
        warehouse=inventory_warehouse,
        batch=active_batch,
        quality_status=QualityStatus.OBSERVED,
        physical_quantity=2,
        blocked_quantity=0,
    )
    with pytest.raises(ValidationError, match="estado de calidad"):
        invalid_balance.full_clean()
    serial_balance = StockBalance(
        product=serial_product,
        warehouse=inventory_warehouse,
        serial_number=active_serial,
        physical_quantity=2,
    )
    with pytest.raises(ValidationError, match="cero y uno"):
        serial_balance.full_clean()
