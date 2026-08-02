from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from apps.audit.models import ReservationAuditEvent
from apps.inventory.models import StockBalance
from apps.orders.services import (
    approve_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
)
from apps.reservations.forms import (
    CreateReservationForm,
    ExpectedReservationVersionForm,
    ReleaseReservationForm,
    ReservationOptionsForm,
)
from apps.reservations.models import (
    ReservationLedgerEntry,
    StockReservation,
    StockReservationAllocation,
    StockReservationLine,
)
from apps.reservations.policies import (
    ensure_reservation_visible,
    require_active_permission,
    visible_stock_reservations,
)
from apps.reservations.services import create_stock_reservation
from apps.traceability.models import Batch, QualityStatus, SerialNumber
from apps.warehouses.models import WarehouseLocation

pytestmark = pytest.mark.django_db


def approve(factory, users, *, product=None, quantity=Decimal("2")):
    request = factory(product=product, quantity=quantity)
    submit_commercial_request(request_id=request.pk, actor=users["advisor"], expected_version=1)
    start_commercial_request_review(
        request_id=request.pk, actor=users["operator"], expected_version=2
    )
    return approve_commercial_request(
        request_id=request.pk, actor=users["operator"], expected_version=3
    ).request


def setup_reservation(factory, users, product, warehouse, *, quantity=Decimal("2")):
    warehouse.allows_commercial_reservations = True
    warehouse.save(update_fields=("allows_commercial_reservations",))
    StockBalance.objects.create(
        product=product,
        warehouse=warehouse,
        physical_quantity=Decimal("5"),
        quality_status=QualityStatus.RELEASED,
    )
    request = approve(factory, users, product=product, quantity=quantity)
    return create_stock_reservation(
        commercial_request_id=request.pk,
        actor=users["warehouse_operator"],
        expected_request_version=request.version,
    ).reservation


def test_reservation_validation_and_protected_writes(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
    second_inventory_warehouse,
):
    reservation = setup_reservation(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    assert reservation.is_active
    assert reservation.total_requested_quantity == 2
    assert reservation.total_reserved_quantity == 2
    assert reservation.total_shortage_quantity == 0
    with pytest.raises(ValidationError, match="eliminarse"):
        StockReservation.objects.all().delete()
    with pytest.raises(ValidationError, match="servicios"):
        reservation.save()

    request = reservation.commercial_request
    invalid = StockReservation(
        commercial_request=request,
        status=StockReservation.Status.RESERVED,
        reservation_mode=StockReservation.ReservationMode.FULL_ONLY,
        allow_cross_warehouse=False,
        request_version=request.version - 1,
        expires_at=timezone.now() - timedelta(seconds=1),
        reserved_at=timezone.now(),
        reserved_by=order_users["warehouse_operator"],
        version=0,
    )
    with pytest.raises(ValidationError) as exc:
        invalid.full_clean()
    assert "request_version" in exc.value.message_dict
    assert "preferred_warehouse" in exc.value.message_dict
    assert "expires_at" in exc.value.message_dict
    assert "version" in exc.value.message_dict
    with pytest.raises(ValidationError, match="servicios"):
        invalid.save()

    second_inventory_warehouse.allows_commercial_reservations = False
    invalid.preferred_warehouse = second_inventory_warehouse
    invalid.allow_cross_warehouse = True
    invalid.request_version = request.version
    invalid.expires_at = timezone.now() + timedelta(hours=1)
    invalid.version = 1
    with pytest.raises(ValidationError, match="no admite"):
        invalid.full_clean()


def test_line_calculations_relations_and_immutability(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    reservation = setup_reservation(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    line = reservation.lines.prefetch_related("allocations").get()
    assert line.reserved_quantity == 2
    assert line.shortage_quantity == 0
    assert line.is_fully_reserved
    assert str(line).endswith("línea 1")
    with pytest.raises(ValidationError, match="inmutable"):
        StockReservationLine.objects.filter(pk=line.pk).update(line_number=9)
    with pytest.raises(ValidationError, match="inmutable"):
        StockReservationLine.objects.all().delete()

    other = order_request_factory(quantity=Decimal("1"))
    invalid = StockReservationLine(
        reservation=reservation,
        commercial_request_line=other.lines.get(),
        line_number=2,
        product=inventory_product,
        requested_quantity_snapshot=Decimal("9"),
    )
    with pytest.raises(ValidationError) as exc:
        invalid.full_clean()
    assert "commercial_request_line" in exc.value.message_dict
    assert "requested_quantity_snapshot" in exc.value.message_dict
    with pytest.raises(ValidationError, match="inmutables"):
        invalid.save()


def test_allocation_validation_covers_dimensions_eligibility_and_tracking(
    order_request_factory,
    order_users,
    inventory_product,
    batch_product,
    serial_product,
    inventory_warehouse,
    second_inventory_warehouse,
):
    reservation = setup_reservation(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    line = reservation.lines.get()
    allocation = line.allocations.get()
    assert str(allocation).endswith("2.000000")
    candidate = StockReservationAllocation(
        reservation_line=line,
        stock_balance=allocation.stock_balance,
        product=inventory_product,
        warehouse=inventory_warehouse,
        quality_status=QualityStatus.RELEASED,
        quantity=Decimal("4"),
        reserved_at=timezone.now(),
        reserved_by=order_users["warehouse_operator"],
    )
    with pytest.raises(ValidationError, match="asignable"):
        candidate.full_clean()
    candidate.quantity = Decimal("1")
    candidate.warehouse = second_inventory_warehouse
    candidate.quality_status = QualityStatus.QUARANTINE
    with pytest.raises(ValidationError) as exc:
        candidate.full_clean()
    assert "stock_balance" in exc.value.message_dict
    assert "quality_status" in exc.value.message_dict

    batch = Batch.objects.create(
        product=batch_product,
        code="EDGE-EXPIRED",
        expiry_date=timezone.localdate() - timedelta(days=1),
    )
    batch_balance = StockBalance.objects.create(
        product=batch_product,
        warehouse=inventory_warehouse,
        batch=batch,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("1"),
    )
    candidate.stock_balance = batch_balance
    candidate.product = batch_product
    candidate.warehouse = inventory_warehouse
    candidate.batch = batch
    candidate.quality_status = QualityStatus.RELEASED
    with pytest.raises(ValidationError, match="vigente"):
        candidate.full_clean()

    serial = SerialNumber.objects.create(
        product=serial_product, serial_number="EDGE-INACTIVE", is_active=False
    )
    serial_balance = StockBalance.objects.create(
        product=serial_product,
        warehouse=inventory_warehouse,
        serial_number=serial,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("1"),
    )
    candidate.stock_balance = serial_balance
    candidate.product = serial_product
    candidate.batch = None
    candidate.serial_number = serial
    candidate.quantity = Decimal("2")
    with pytest.raises(ValidationError) as exc:
        candidate.full_clean()
    assert "serial_number" in exc.value.message_dict


def test_allocation_location_actor_and_product_validation(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
    second_inventory_warehouse,
):
    reservation = setup_reservation(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    line = reservation.lines.get()
    balance = line.allocations.get().stock_balance
    location = WarehouseLocation.objects.create(
        warehouse=second_inventory_warehouse, code="EDGE-LOC", is_active=False
    )
    actor = order_users["warehouse_operator"]
    actor.is_active = False
    actor.save(update_fields=("is_active",))
    inventory_product.is_active = False
    inventory_product.save(update_fields=("is_active",))
    candidate = StockReservationAllocation(
        reservation_line=line,
        stock_balance=balance,
        product=inventory_product,
        warehouse=inventory_warehouse,
        location=location,
        quality_status=QualityStatus.RELEASED,
        quantity=Decimal("1"),
        reserved_at=timezone.now(),
        reserved_by=actor,
    )
    with pytest.raises(ValidationError) as exc:
        candidate.full_clean()
    assert "location" in exc.value.message_dict
    assert "product" in exc.value.message_dict
    assert "reserved_by" in exc.value.message_dict
    with pytest.raises(ValidationError, match="servicios"):
        candidate.save()


def test_ledger_validations_audit_immutability_and_policy_boundaries(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    reservation = setup_reservation(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    allocation = reservation.lines.get().allocations.get()
    entry = reservation.ledger_entries.get()
    assert str(entry).startswith(reservation.reservation_number)
    invalid = ReservationLedgerEntry(
        effective_at=timezone.now(),
        reservation=reservation,
        reservation_line=allocation.reservation_line,
        allocation=allocation,
        stock_balance=allocation.stock_balance,
        event_type=ReservationLedgerEntry.EventType.RELEASED,
        quantity_delta=allocation.quantity,
        reserved_balance_after=Decimal("0"),
    )
    with pytest.raises(ValidationError, match="negativo"):
        invalid.full_clean()
    invalid.event_type = ReservationLedgerEntry.EventType.RESERVED
    invalid.quantity_delta = -allocation.quantity
    with pytest.raises(ValidationError, match="positivo"):
        invalid.full_clean()
    with pytest.raises(ValidationError, match="inmutable"):
        invalid.save()
    with pytest.raises(ValidationError, match="inmutable"):
        entry.delete()

    event = ReservationAuditEvent.objects.filter(reservation=reservation).first()
    event.metadata = {"changed": True}
    with pytest.raises(ValidationError, match="inmutables"):
        event.save()
    with pytest.raises(ValidationError, match="inmutables"):
        ReservationAuditEvent.objects.all().delete()

    assert visible_stock_reservations(order_users["advisor"]).filter(pk=reservation.pk).exists()
    assert not visible_stock_reservations(order_users["other_advisor"]).exists()
    assert visible_stock_reservations(order_users["warehouse_manager"]).count() == 1
    ensure_reservation_visible(actor=order_users["advisor"], reservation=reservation)
    with pytest.raises(PermissionDenied):
        ensure_reservation_visible(actor=order_users["other_advisor"], reservation=reservation)
    with pytest.raises(PermissionDenied, match="activo"):
        require_active_permission(None, "reservations.preview_stock_reservation")
    with pytest.raises(PermissionDenied, match="permiso"):
        require_active_permission(order_users["advisor"], "reservations.preview_stock_reservation")


def test_reservation_forms_cover_valid_and_invalid_options(
    inventory_warehouse,
):
    invalid = ReservationOptionsForm({"preferred_warehouse": "", "allow_cross_warehouse": ""})
    assert not invalid.is_valid()
    inventory_warehouse.allows_commercial_reservations = True
    inventory_warehouse.save(update_fields=("allows_commercial_reservations",))
    valid = ReservationOptionsForm(
        {
            "preferred_warehouse": inventory_warehouse.pk,
            "allow_cross_warehouse": "",
            "allow_partial": "on",
        }
    )
    assert valid.is_valid()
    assert CreateReservationForm(
        {
            "preferred_warehouse": inventory_warehouse.pk,
            "allow_cross_warehouse": "on",
            "expected_request_version": 1,
        }
    ).is_valid()
    assert ExpectedReservationVersionForm({"expected_version": 1}).is_valid()
    assert ReleaseReservationForm({"expected_version": 1, "reason": "Motivo sintético"}).is_valid()


def test_additional_model_guards_cover_terminal_and_relation_boundaries(
    order_request_factory,
    order_users,
    inventory_product,
    batch_product,
    inventory_warehouse,
):
    reservation = setup_reservation(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    assert reservation.commercial_request.request_number in str(reservation)
    with pytest.raises(ValidationError, match="eliminarse"):
        reservation.delete()

    inactive_actor = order_users["other_advisor"]
    inactive_actor.is_active = False
    inactive_actor.save(update_fields=("is_active",))
    request = reservation.commercial_request
    invalid_reservation = StockReservation(
        commercial_request=request,
        status=StockReservation.Status.RESERVED,
        reservation_mode=StockReservation.ReservationMode.FULL_ONLY,
        allow_cross_warehouse=True,
        request_version=request.version,
        expires_at=timezone.now() + timedelta(hours=1),
        reserved_at=timezone.now(),
        reserved_by=inactive_actor,
        version=1,
    )
    with pytest.raises(ValidationError) as exc:
        invalid_reservation.full_clean()
    assert "reserved_by" in exc.value.message_dict

    request.status = request.Status.CANCELLED
    request._workflow_write = True
    request._service_write = True
    request.save(update_fields=("status", "updated_at"))
    with pytest.raises(ValidationError) as exc:
        invalid_reservation.full_clean()
    assert "commercial_request" in exc.value.message_dict

    StockReservation.objects.filter(pk=reservation.pk).service_update(
        status=StockReservation.Status.RELEASED
    )
    reservation.refresh_from_db()
    reservation._reservation_service_write = True
    with pytest.raises(ValidationError, match="terminal"):
        reservation.save(update_fields=("updated_at",))

    line = reservation.lines.get()
    other_line = order_request_factory(product=batch_product, quantity=Decimal("1")).lines.get()
    invalid_line = StockReservationLine(
        reservation=reservation,
        commercial_request_line=other_line,
        line_number=2,
        product=inventory_product,
        requested_quantity_snapshot=Decimal("0"),
    )
    with pytest.raises(ValidationError) as exc:
        invalid_line.full_clean()
    assert "product" in exc.value.message_dict
    assert "requested_quantity_snapshot" in exc.value.message_dict

    allocation = line.allocations.get()
    allocation.release_reason = "Cambio interno sintético"
    allocation._reservation_service_write = True
    allocation.save(update_fields=("release_reason",))
    assert not hasattr(allocation, "_reservation_service_write")
    with pytest.raises(ValidationError, match="eliminarse"):
        allocation.delete()

    batch = Batch.objects.create(product=batch_product, code="EDGE-TRACKING")
    tracking_candidate = StockReservationAllocation(
        reservation_line=line,
        stock_balance=allocation.stock_balance,
        product=inventory_product,
        warehouse=inventory_warehouse,
        batch=batch,
        quality_status=QualityStatus.RELEASED,
        quantity=Decimal("0"),
        reserved_at=timezone.now(),
        reserved_by=order_users["warehouse_operator"],
    )
    with pytest.raises(ValidationError) as exc:
        tracking_candidate.full_clean()
    assert "quantity" in exc.value.message_dict
    assert "product" in exc.value.message_dict
    tracking_candidate.product = batch_product
    tracking_candidate.batch = None
    tracking_candidate.quantity = Decimal("1")
    with pytest.raises(ValidationError) as exc:
        tracking_candidate.full_clean()
    assert "batch" in exc.value.message_dict


def test_ledger_relation_validation_rejects_every_mismatched_projection(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
    second_inventory_warehouse,
):
    first = setup_reservation(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    second_inventory_warehouse.allows_commercial_reservations = True
    second_inventory_warehouse.save(update_fields=("allows_commercial_reservations",))
    StockBalance.objects.create(
        product=inventory_product,
        warehouse=second_inventory_warehouse,
        physical_quantity=Decimal("1"),
        quality_status=QualityStatus.RELEASED,
    )
    second_request = approve(order_request_factory, order_users, quantity=Decimal("1"))
    second = create_stock_reservation(
        commercial_request_id=second_request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=second_request.version,
        preferred_warehouse_id=second_inventory_warehouse.pk,
        allow_cross_warehouse=False,
    ).reservation
    first_allocation = first.lines.get().allocations.get()
    second_allocation = second.lines.get().allocations.get()
    base = {
        "effective_at": timezone.now(),
        "allocation": second_allocation,
        "event_type": ReservationLedgerEntry.EventType.RESERVED,
        "reserved_balance_after": Decimal("0"),
    }
    invalid_reservation = ReservationLedgerEntry(
        **base,
        reservation=first,
        reservation_line=second_allocation.reservation_line,
        stock_balance=second_allocation.stock_balance,
        quantity_delta=second_allocation.quantity,
    )
    with pytest.raises(ValidationError, match="reserva no coincide"):
        invalid_reservation.full_clean()

    invalid_line = ReservationLedgerEntry(
        **base,
        reservation=second,
        reservation_line=first_allocation.reservation_line,
        stock_balance=second_allocation.stock_balance,
        quantity_delta=second_allocation.quantity,
    )
    with pytest.raises(ValidationError, match="línea no coincide"):
        invalid_line.full_clean()

    invalid_balance = ReservationLedgerEntry(
        **base,
        reservation=second,
        reservation_line=second_allocation.reservation_line,
        stock_balance=first_allocation.stock_balance,
        quantity_delta=second_allocation.quantity,
    )
    with pytest.raises(ValidationError, match="saldo no coincide"):
        invalid_balance.full_clean()

    invalid_delta = ReservationLedgerEntry(
        **base,
        reservation=second,
        reservation_line=second_allocation.reservation_line,
        stock_balance=second_allocation.stock_balance,
        quantity_delta=Decimal("9"),
    )
    with pytest.raises(ValidationError, match="delta debe coincidir"):
        invalid_delta.full_clean()
