from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.audit.models import ReservationAuditEvent
from apps.inventory.models import StockBalance, StockLedgerEntry, StockMovement
from apps.inventory.services import post_stock_movement
from apps.orders.models import CommercialRequest
from apps.orders.services import (
    approve_commercial_request,
    cancel_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
)
from apps.reservations.models import (
    ReservationLedgerEntry,
    StockReservation,
    StockReservationAllocation,
)
from apps.reservations.services import (
    ReservationConcurrencyError,
    ReservationShortageError,
    cancel_stock_reservation_for_request,
    create_stock_reservation,
    expire_stock_reservation,
    preview_stock_reservation,
    release_stock_reservation,
    top_up_stock_reservation,
)
from apps.traceability.models import Batch, QualityStatus, SerialNumber

pytestmark = pytest.mark.django_db


def approve(request, users):
    submit_commercial_request(
        request_id=request.pk, actor=users["advisor"], expected_version=request.version
    )
    start_commercial_request_review(
        request_id=request.pk, actor=users["operator"], expected_version=2
    )
    return approve_commercial_request(
        request_id=request.pk, actor=users["operator"], expected_version=3
    ).request


def eligible(warehouse, priority=100):
    warehouse.allows_commercial_reservations = True
    warehouse.reservation_priority = priority
    warehouse.save(update_fields=("allows_commercial_reservations", "reservation_priority"))
    return warehouse


def balance(product, warehouse, quantity, *, location=None, batch=None, serial=None):
    return StockBalance.objects.create(
        product=product,
        warehouse=warehouse,
        location=location,
        batch=batch,
        serial_number=serial,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal(quantity),
    )


def test_none_full_reservation_and_release_do_not_create_physical_history(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
    inventory_location,
):
    warehouse = eligible(inventory_warehouse)
    stock = balance(inventory_product, warehouse, "8", location=inventory_location)
    request = approve(order_request_factory(quantity=Decimal("5")), order_users)
    before_movements = StockMovement.objects.count()
    before_ledger = StockLedgerEntry.objects.count()

    result = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
    )
    reservation = result.reservation
    stock.refresh_from_db()
    assert reservation.status == StockReservation.Status.RESERVED
    assert stock.physical_quantity == 8
    assert stock.reserved_quantity == 5
    assert stock.available_quantity == 3
    assert StockMovement.objects.count() == before_movements
    assert StockLedgerEntry.objects.count() == before_ledger
    assert ReservationLedgerEntry.objects.get().quantity_delta == 5

    released = release_stock_reservation(
        reservation_id=reservation.pk,
        actor=order_users["warehouse_manager"],
        expected_version=reservation.version,
        reason="Solicitud reprogramada",
    )
    stock.refresh_from_db()
    assert released.reservation.status == StockReservation.Status.RELEASED
    assert stock.physical_quantity == 8
    assert stock.reserved_quantity == 0
    assert ReservationLedgerEntry.objects.count() == 2
    assert StockMovement.objects.count() == before_movements
    assert StockLedgerEntry.objects.count() == before_ledger


def test_full_only_rolls_back_and_partial_can_be_topped_up(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    warehouse = eligible(inventory_warehouse)
    stock = balance(inventory_product, warehouse, "2")
    request = approve(order_request_factory(quantity=Decimal("5")), order_users)
    assert preview_stock_reservation(
        commercial_request=request,
        actor=order_users["warehouse_operator"],
    ).has_shortage
    with pytest.raises(ReservationShortageError):
        create_stock_reservation(
            commercial_request_id=request.pk,
            actor=order_users["warehouse_operator"],
            expected_request_version=request.version,
        )
    stock.refresh_from_db()
    assert stock.reserved_quantity == 0
    assert StockReservation.objects.count() == 0
    assert ReservationLedgerEntry.objects.count() == 0

    result = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
        allow_partial=True,
    )
    reservation = result.reservation
    assert reservation.status == StockReservation.Status.PARTIALLY_RESERVED
    assert reservation.total_shortage_quantity == 3
    stock.physical_quantity = Decimal("5")
    stock._inventory_service_write = True
    stock.save(update_fields=("physical_quantity", "updated_at"))
    topped = top_up_stock_reservation(
        reservation_id=reservation.pk,
        actor=order_users["warehouse_operator"],
        expected_version=reservation.version,
    )
    assert topped.added_quantity == 3
    assert topped.reservation.status == StockReservation.Status.RESERVED
    stock.refresh_from_db()
    assert stock.reserved_quantity == 5


def test_batch_fefo_precedes_preferred_warehouse(
    order_request_factory,
    order_users,
    batch_product,
    inventory_warehouse,
    second_inventory_warehouse,
):
    preferred = eligible(inventory_warehouse, priority=1)
    other = eligible(second_inventory_warehouse, priority=200)
    later = Batch.objects.create(
        product=batch_product,
        code="LATE",
        expiry_date=timezone.localdate() + timedelta(days=100),
    )
    earlier = Batch.objects.create(
        product=batch_product,
        code="EARLY",
        expiry_date=timezone.localdate() + timedelta(days=10),
    )
    balance(batch_product, preferred, "5", batch=later)
    early_balance = balance(batch_product, other, "5", batch=earlier)
    request = approve(
        order_request_factory(product=batch_product, quantity=Decimal("3")), order_users
    )
    preview = preview_stock_reservation(
        commercial_request=request,
        preferred_warehouse=preferred,
        actor=order_users["warehouse_operator"],
    )
    assert preview.lines[0].allocations[0].stock_balance_id == early_balance.pk
    result = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
        preferred_warehouse_id=preferred.pk,
    )
    allocation = result.reservation.lines.get().allocations.get()
    assert allocation.batch == earlier


def test_serial_reservation_selects_unique_active_series(
    order_request_factory,
    order_users,
    serial_product,
    inventory_warehouse,
):
    warehouse = eligible(inventory_warehouse)
    first = SerialNumber.objects.create(product=serial_product, serial_number="SER-001-A")
    second = SerialNumber.objects.create(product=serial_product, serial_number="SER-002-A")
    balance(serial_product, warehouse, "1", serial=first)
    balance(serial_product, warehouse, "1", serial=second)
    request = approve(
        order_request_factory(product=serial_product, quantity=Decimal("2")), order_users
    )
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
    ).reservation
    allocations = reservation.lines.get().allocations.all()
    assert allocations.count() == 2
    assert set(allocations.values_list("serial_number_id", flat=True)) == {
        first.pk,
        second.pk,
    }
    assert all(item.quantity == 1 for item in allocations)


def test_cross_warehouse_priority_and_restricted_mode(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
    second_inventory_warehouse,
):
    first = eligible(inventory_warehouse, priority=20)
    second = eligible(second_inventory_warehouse, priority=5)
    balance(inventory_product, first, "2")
    balance(inventory_product, second, "4")
    request = approve(order_request_factory(quantity=Decimal("5")), order_users)
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
        allow_cross_warehouse=True,
    ).reservation
    quantities = {
        item.warehouse_id: item.quantity
        for item in reservation.lines.get().allocations.order_by("pk")
    }
    assert quantities == {second.pk: Decimal("4"), first.pk: Decimal("1")}

    other = approve(order_request_factory(quantity=Decimal("3")), order_users)
    with pytest.raises(ReservationShortageError):
        create_stock_reservation(
            commercial_request_id=other.pk,
            actor=order_users["warehouse_operator"],
            expected_request_version=other.version,
            preferred_warehouse_id=first.pk,
            allow_cross_warehouse=False,
        )


def test_double_create_and_double_release_are_idempotent(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    stock = balance(inventory_product, eligible(inventory_warehouse), "5")
    request = approve(order_request_factory(quantity=Decimal("3")), order_users)
    first = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
    )
    second = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
    )
    assert second.already_applied
    assert second.reservation.pk == first.reservation.pk
    assert StockReservationAllocation.objects.count() == 1
    release = release_stock_reservation(
        reservation_id=first.reservation.pk,
        actor=order_users["warehouse_manager"],
        expected_version=first.reservation.version,
        reason="Liberación de prueba",
    )
    repeated = release_stock_reservation(
        reservation_id=first.reservation.pk,
        actor=order_users["warehouse_manager"],
        expected_version=release.reservation.version,
        reason="Liberación de prueba",
    )
    assert repeated.already_applied
    stock.refresh_from_db()
    assert stock.reserved_quantity == 0
    assert ReservationLedgerEntry.objects.count() == 2


def test_cancel_approved_request_releases_reservation_atomically(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    stock = balance(inventory_product, eligible(inventory_warehouse), "5")
    request = approve(order_request_factory(quantity=Decimal("3")), order_users)
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
    ).reservation
    cancelled = cancel_commercial_request(
        request_id=request.pk,
        actor=order_users["admin"],
        expected_version=request.version,
        note="Cliente retiró la solicitud",
    ).request
    reservation.refresh_from_db()
    stock.refresh_from_db()
    assert cancelled.status == CommercialRequest.Status.CANCELLED
    assert reservation.status == StockReservation.Status.CANCELLED
    assert stock.reserved_quantity == 0
    assert ReservationAuditEvent.objects.filter(
        event_type=ReservationAuditEvent.EventType.RESERVATION_CANCELLED
    ).exists()


def test_physical_issue_cannot_consume_reserved_units(
    order_request_factory,
    order_users,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    movement_factory,
):
    warehouse = eligible(inventory_warehouse)
    stock = balance(inventory_product, warehouse, "5")
    request = approve(order_request_factory(quantity=Decimal("4")), order_users)
    create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
    )
    issue = movement_factory(
        StockMovement.MovementType.ISSUE,
        quantity=Decimal("2"),
        source_warehouse=warehouse,
    )
    with pytest.raises(ValidationError, match="stock reservado"):
        post_stock_movement(issue, inventory_actor)
    stock.refresh_from_db()
    assert stock.physical_quantity == 5
    assert stock.reserved_quantity == 4


def test_preview_rejects_invalid_request_warehouse_and_product(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    draft = order_request_factory()
    with pytest.raises(ValidationError, match="aprobada"):
        preview_stock_reservation(commercial_request=draft.pk)

    request = approve(order_request_factory(), order_users)
    with pytest.raises(ValidationError, match="elegir un almac"):
        preview_stock_reservation(
            commercial_request=request.pk,
            allow_cross_warehouse=False,
            actor=order_users["warehouse_operator"],
        )
    inventory_warehouse.allows_commercial_reservations = False
    inventory_warehouse.save(update_fields=("allows_commercial_reservations",))
    with pytest.raises(ValidationError, match="no admite"):
        preview_stock_reservation(
            commercial_request=request.pk,
            preferred_warehouse=inventory_warehouse.pk,
            allow_cross_warehouse=False,
            actor=order_users["warehouse_operator"],
        )

    eligible(inventory_warehouse)
    inventory_product.is_active = False
    inventory_product.save(update_fields=("is_active", "updated_at"))
    with pytest.raises(ValidationError, match="productos.*activos"):
        preview_stock_reservation(
            commercial_request=request.pk,
            preferred_warehouse=inventory_warehouse.pk,
            allow_cross_warehouse=False,
            actor=order_users["warehouse_operator"],
        )


def test_create_rejects_stale_version_past_expiry_and_zero_stock(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    eligible(inventory_warehouse)
    balance(inventory_product, inventory_warehouse, "5")
    request = approve(order_request_factory(), order_users)
    with pytest.raises(ReservationConcurrencyError, match="versi"):
        create_stock_reservation(
            commercial_request_id=request.pk,
            actor=order_users["warehouse_operator"],
            expected_request_version=request.version - 1,
        )
    assert ReservationAuditEvent.objects.filter(
        commercial_request=request,
        event_type=ReservationAuditEvent.EventType.RESERVATION_STALE_VERSION_REJECTED,
    ).exists()
    with pytest.raises(ValidationError, match="futuro"):
        create_stock_reservation(
            commercial_request_id=request.pk,
            actor=order_users["warehouse_operator"],
            expected_request_version=request.version,
            expires_at=timezone.now() - timedelta(seconds=1),
        )

    StockBalance.objects.update(physical_quantity=Decimal("0"))
    empty_warehouse = eligible(inventory_warehouse)
    no_stock_request = approve(order_request_factory(quantity=Decimal("6")), order_users)
    with pytest.raises(ReservationShortageError):
        create_stock_reservation(
            commercial_request_id=no_stock_request.pk,
            actor=order_users["warehouse_operator"],
            expected_request_version=no_stock_request.version,
            preferred_warehouse_id=empty_warehouse.pk,
            allow_cross_warehouse=False,
            allow_partial=True,
        )


def test_top_up_partial_noop_incremental_completion_and_terminal_rejection(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    warehouse = eligible(inventory_warehouse)
    stock = balance(inventory_product, warehouse, "2")
    request = approve(order_request_factory(quantity=Decimal("5")), order_users)
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
        allow_partial=True,
    ).reservation

    no_stock = top_up_stock_reservation(
        reservation_id=reservation.pk,
        actor=order_users["warehouse_operator"],
        expected_version=reservation.version,
    )
    assert no_stock.already_applied

    stock.physical_quantity = Decimal("3")
    stock._inventory_service_write = True
    stock.save(update_fields=("physical_quantity", "updated_at"))
    incremental = top_up_stock_reservation(
        reservation_id=reservation.pk,
        actor=order_users["warehouse_operator"],
        expected_version=reservation.version,
    )
    assert incremental.added_quantity == 1
    assert incremental.reservation.status == StockReservation.Status.PARTIALLY_RESERVED

    stock.physical_quantity = Decimal("5")
    stock._inventory_service_write = True
    stock.save(update_fields=("physical_quantity", "updated_at"))
    completed = top_up_stock_reservation(
        reservation_id=reservation.pk,
        actor=order_users["warehouse_operator"],
        expected_version=incremental.reservation.version,
    )
    assert completed.reservation.status == StockReservation.Status.RESERVED
    repeated = top_up_stock_reservation(
        reservation_id=reservation.pk,
        actor=order_users["warehouse_operator"],
        expected_version=completed.reservation.version,
    )
    assert repeated.already_applied

    released = release_stock_reservation(
        reservation_id=reservation.pk,
        actor=order_users["warehouse_manager"],
        expected_version=completed.reservation.version,
        reason="Fin de la prueba incremental",
    ).reservation
    with pytest.raises(ValidationError, match="parcial activa"):
        top_up_stock_reservation(
            reservation_id=released.pk,
            actor=order_users["warehouse_operator"],
            expected_version=released.version,
        )


def test_release_cancel_and_expiry_defensive_paths(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    stock = balance(inventory_product, eligible(inventory_warehouse), "5")
    request = approve(order_request_factory(quantity=Decimal("3")), order_users)
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
    ).reservation
    with pytest.raises(ValidationError, match="motivo"):
        release_stock_reservation(
            reservation_id=reservation.pk,
            actor=order_users["warehouse_manager"],
            expected_version=reservation.version,
            reason="  ",
        )
    with pytest.raises(ReservationConcurrencyError, match="versi"):
        release_stock_reservation(
            reservation_id=reservation.pk,
            actor=order_users["warehouse_manager"],
            expected_version=reservation.version + 1,
            reason="Versi\u00f3n obsoleta",
        )
    with pytest.raises(ValidationError, match="todav"):
        expire_stock_reservation(
            reservation=reservation.pk,
            actor=order_users["warehouse_manager"],
        )

    StockReservation.objects.filter(pk=reservation.pk).service_update(status="UNKNOWN")
    with pytest.raises(ValidationError, match="no est"):
        release_stock_reservation(
            reservation_id=reservation.pk,
            actor=order_users["warehouse_manager"],
            expected_version=reservation.version,
            reason="Estado defensivo",
        )
    StockReservation.objects.filter(pk=reservation.pk).service_update(
        status=StockReservation.Status.RESERVED
    )

    stock.__class__.objects.filter(pk=stock.pk).update(reserved_quantity=Decimal("0"))
    with pytest.raises(ValidationError, match="inconsistente"):
        release_stock_reservation(
            reservation_id=reservation.pk,
            actor=order_users["warehouse_manager"],
            expected_version=reservation.version,
            reason="Saldo alterado",
        )

    stock.__class__.objects.filter(pk=stock.pk).update(reserved_quantity=Decimal("3"))
    released = release_stock_reservation(
        reservation_id=reservation.pk,
        actor=order_users["warehouse_manager"],
        expected_version=reservation.version,
        reason="Liberaci\u00f3n v\u00e1lida",
    )
    expired_again = expire_stock_reservation(
        reservation=released.reservation,
        actor=order_users["warehouse_manager"],
    )
    assert expired_again.already_applied

    no_reservation = approve(order_request_factory(quantity=Decimal("1")), order_users)
    assert (
        cancel_stock_reservation_for_request(
            commercial_request=no_reservation,
            actor=order_users["operator"],
            reason="Sin reserva activa",
        )
        is None
    )
