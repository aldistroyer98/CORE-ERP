from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from apps.fulfillment.models import FulfillmentOrder, Package
from apps.fulfillment.services import (
    add_picking_line_to_package,
    complete_packing,
    complete_picking,
    create_package,
    record_picked_quantity,
    release_request_to_warehouse,
    seal_package,
    start_picking,
    verify_picking,
)
from apps.inventory.models import StockBalance, StockMovement
from apps.inventory.services import post_stock_movement
from apps.orders.services import (
    approve_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
)
from apps.reservations.models import (
    ReservationLedgerEntry,
    StockReservation,
    StockReservationAllocation,
)
from apps.reservations.services import (
    cancel_stock_reservation_for_request,
    create_stock_reservation,
    expire_stock_reservation,
    recalculate_stock_reservation_allocation_status,
    recalculate_stock_reservation_status,
    release_stock_reservation,
    reservation_quantity_summary,
    top_up_stock_reservation,
)
from apps.shipping.models import ReservationConsumption, Shipment
from apps.shipping.services import (
    create_shipment,
    dispatch_shipment,
    prepare_shipment_from_packages,
)
from apps.traceability.models import QualityStatus

pytestmark = pytest.mark.django_db


@dataclass
class ConsumptionContext:
    actor: object
    request: object
    reservation: StockReservation
    allocation: StockReservationAllocation
    balance: StockBalance
    fulfillment: FulfillmentOrder
    shipment: Shipment


def _approve_request(commercial_request, actor):
    submit_commercial_request(
        request_id=commercial_request.pk,
        actor=actor,
        expected_version=commercial_request.version,
    )
    start_commercial_request_review(
        request_id=commercial_request.pk,
        actor=actor,
        expected_version=2,
    )
    return approve_commercial_request(
        request_id=commercial_request.pk,
        actor=actor,
        expected_version=3,
    ).request


def _build_consumed_dispatch(
    *,
    actor,
    verifier,
    order_request_factory,
    product,
    warehouse,
    requested,
    physical,
    dispatched,
) -> ConsumptionContext:
    requested_quantity = Decimal(requested)
    physical_quantity = Decimal(physical)
    dispatched_quantity = Decimal(dispatched)
    warehouse.allows_commercial_reservations = True
    warehouse.save(update_fields=("allows_commercial_reservations",))
    balance = StockBalance.objects.create(
        product=product,
        warehouse=warehouse,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=physical_quantity,
    )
    commercial_request = _approve_request(
        order_request_factory(
            actor=actor,
            advisor=actor,
            product=product,
            quantity=requested_quantity,
        ),
        actor,
    )
    initially_partial = physical_quantity < requested_quantity
    reservation = create_stock_reservation(
        commercial_request_id=commercial_request.pk,
        actor=actor,
        expected_request_version=commercial_request.version,
        preferred_warehouse_id=warehouse.pk,
        allow_cross_warehouse=False,
        allow_partial=initially_partial,
    ).reservation
    fulfillment = release_request_to_warehouse(
        commercial_request_id=commercial_request.pk,
        actor=actor,
        expected_request_version=commercial_request.version,
        allow_partial_reservation=initially_partial,
        partial_reason="Atención parcial controlada" if initially_partial else "",
    ).fulfillment_order
    picking = fulfillment.picking_lists.get()
    picking = start_picking(
        picking_list_id=picking.pk,
        actor=actor,
        expected_version=picking.version,
    ).picking_list
    picking_line = picking.lines.get()
    picking = record_picked_quantity(
        picking_line_id=picking_line.pk,
        quantity=picking_line.reserved_quantity_snapshot,
        actor=actor,
        expected_version=picking.version,
    ).picking_list
    picking = complete_picking(
        picking_list_id=picking.pk,
        actor=actor,
        expected_version=picking.version,
    ).picking_list
    verify_picking(
        picking_list_id=picking.pk,
        actor=verifier,
        expected_version=picking.version,
        verification_notes="Verificación independiente de consumo",
    )
    picking_line.refresh_from_db()
    fulfillment.refresh_from_db()
    package = create_package(
        fulfillment_order_id=fulfillment.pk,
        origin_warehouse_id=warehouse.pk,
        package_type=Package.PackageType.BOX,
        actor=actor,
        expected_version=fulfillment.version,
    ).package
    package = add_picking_line_to_package(
        package_id=package.pk,
        picking_line_id=picking_line.pk,
        quantity=dispatched_quantity,
        actor=actor,
        expected_version=package.version,
    ).package
    package = seal_package(
        package_id=package.pk,
        actor=actor,
        expected_version=package.version,
        seal_number="EDGE-CONSUMPTION",
    ).package
    if dispatched_quantity == requested_quantity:
        fulfillment.refresh_from_db()
        complete_packing(
            fulfillment_order_id=fulfillment.pk,
            actor=actor,
            expected_version=fulfillment.version,
        )
    fulfillment.refresh_from_db()
    shipment = create_shipment(
        fulfillment_order_id=fulfillment.pk,
        actor=actor,
        origin_warehouse=warehouse,
        shipment_type=Shipment.ShipmentType.COMPANY_VEHICLE,
        allow_partial_dispatch=dispatched_quantity < requested_quantity,
        partial_dispatch_reason=(
            "Despacho parcial para probar el remanente"
            if dispatched_quantity < requested_quantity
            else ""
        ),
    )
    shipment = prepare_shipment_from_packages(
        shipment_id=shipment.pk,
        package_ids=[package.pk],
        actor=actor,
        expected_version=shipment.version,
    ).shipment
    shipment = dispatch_shipment(
        shipment_id=shipment.pk,
        actor=actor,
        expected_version=shipment.version,
    ).shipment
    reservation.refresh_from_db()
    allocation = StockReservationAllocation.objects.with_consumed_quantity().get(
        reservation_line__reservation=reservation
    )
    balance.refresh_from_db()
    fulfillment.refresh_from_db()
    return ConsumptionContext(
        actor=actor,
        request=commercial_request,
        reservation=reservation,
        allocation=allocation,
        balance=balance,
        fulfillment=fulfillment,
        shipment=shipment,
    )


@pytest.fixture
def consumption_verifier(django_user_model):
    return django_user_model.objects.create_superuser(
        username="reservation-consumption-verifier",
        email="reservation-consumption-verifier@example.invalid",
        password="TestPass!2468",
    )


@pytest.fixture
def partial_consumption_context(
    inventory_actor,
    consumption_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    return _build_consumed_dispatch(
        actor=inventory_actor,
        verifier=consumption_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        requested="10",
        physical="10",
        dispatched="4",
    )


@pytest.fixture
def fully_consumed_context(
    inventory_actor,
    consumption_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    return _build_consumed_dispatch(
        actor=inventory_actor,
        verifier=consumption_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        requested="5",
        physical="5",
        dispatched="5",
    )


def test_partial_consumption_properties_preserve_coverage_and_active_remainder(
    partial_consumption_context,
):
    context = partial_consumption_context
    reservation = StockReservation.objects.prefetch_related("lines__allocations").get(
        pk=context.reservation.pk
    )
    line = list(reservation.lines.all())[0]
    allocation = list(line.allocations.all())[0]
    summary = reservation_quantity_summary(reservation)

    assert reservation.status == StockReservation.Status.PARTIALLY_CONSUMED
    assert reservation.is_active
    assert allocation.status == StockReservationAllocation.Status.PARTIALLY_CONSUMED
    assert allocation.quantity == Decimal("10")
    assert allocation.consumed_quantity == Decimal("4")
    assert allocation.active_quantity == Decimal("6")
    assert allocation.terminal_quantity == Decimal("0")
    assert allocation.is_active_for_consumption
    assert line.active_reserved_quantity == Decimal("6")
    assert line.reserved_quantity == Decimal("6")
    assert line.consumed_quantity == Decimal("4")
    assert line.covered_quantity == Decimal("10")
    assert line.shortage_quantity == Decimal("0")
    assert line.is_fully_reserved
    assert reservation.total_requested_quantity == Decimal("10")
    assert reservation.total_reserved_quantity == Decimal("6")
    assert reservation.total_consumed_quantity == Decimal("4")
    assert reservation.total_covered_quantity == Decimal("10")
    assert reservation.total_shortage_quantity == Decimal("0")
    assert summary.requested_quantity == Decimal("10")
    assert summary.active_quantity == Decimal("6")
    assert summary.consumed_quantity == Decimal("4")
    assert summary.shortage_quantity == Decimal("0")
    assert line._reservation_quantity_cache == (Decimal("6"), Decimal("4"))


def test_full_consumption_is_terminal_without_active_or_terminal_remainder(
    fully_consumed_context,
):
    context = fully_consumed_context
    reservation = StockReservation.objects.get(pk=context.reservation.pk)
    line = reservation.lines.get()
    allocation = StockReservationAllocation.objects.with_consumed_quantity().get(
        reservation_line=line
    )
    context.balance.refresh_from_db()

    assert reservation.status == StockReservation.Status.CONSUMED
    assert not reservation.is_active
    assert allocation.status == StockReservationAllocation.Status.CONSUMED
    assert allocation.consumed_quantity == Decimal("5")
    assert allocation.active_quantity == Decimal("0")
    assert allocation.terminal_quantity == Decimal("0")
    assert not allocation.is_active_for_consumption
    assert line.active_reserved_quantity == Decimal("0")
    assert line.consumed_quantity == Decimal("5")
    assert line.covered_quantity == Decimal("5")
    assert line.shortage_quantity == Decimal("0")
    assert reservation.total_reserved_quantity == Decimal("0")
    assert reservation.total_consumed_quantity == Decimal("5")
    assert reservation.total_covered_quantity == Decimal("5")
    assert reservation.total_shortage_quantity == Decimal("0")
    assert context.balance.physical_quantity == Decimal("0")
    assert context.balance.reserved_quantity == Decimal("0")
    assert ReservationConsumption.objects.get().quantity == Decimal("5")

    repeated_release = release_stock_reservation(
        reservation_id=reservation.pk,
        actor=context.actor,
        expected_version=reservation.version,
        reason="No existe remanente",
    )
    assert repeated_release.already_applied
    assert not ReservationLedgerEntry.objects.filter(
        event_type=ReservationLedgerEntry.EventType.RELEASED
    ).exists()


@pytest.mark.parametrize(
    ("action", "terminal_status", "allocation_status", "ledger_event"),
    (
        (
            "release",
            StockReservation.Status.RELEASED,
            StockReservationAllocation.Status.RELEASED,
            ReservationLedgerEntry.EventType.RELEASED,
        ),
        (
            "cancel",
            StockReservation.Status.CANCELLED,
            StockReservationAllocation.Status.CANCELLED,
            ReservationLedgerEntry.EventType.CANCELLED,
        ),
        (
            "expire",
            StockReservation.Status.EXPIRED,
            StockReservationAllocation.Status.EXPIRED,
            ReservationLedgerEntry.EventType.EXPIRED,
        ),
    ),
)
def test_terminal_actions_release_only_the_unconsumed_remainder(
    partial_consumption_context,
    action,
    terminal_status,
    allocation_status,
    ledger_event,
):
    context = partial_consumption_context
    reservation = context.reservation
    if action == "release":
        result = release_stock_reservation(
            reservation_id=reservation.pk,
            actor=context.actor,
            expected_version=reservation.version,
            reason="Cierre del remanente activo",
        )
    elif action == "cancel":
        with transaction.atomic():
            result = cancel_stock_reservation_for_request(
                commercial_request=context.request,
                actor=context.actor,
                reason="Solicitud comercial cancelada",
            )
    else:
        StockReservation.objects.filter(pk=reservation.pk).service_update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )
        reservation.refresh_from_db()
        result = expire_stock_reservation(reservation=reservation, actor=context.actor)

    reservation = result.reservation
    allocation = StockReservationAllocation.objects.with_consumed_quantity().get(
        pk=context.allocation.pk
    )
    line = reservation.lines.get()
    context.balance.refresh_from_db()
    consumption = ReservationConsumption.objects.get(allocation=allocation)
    terminal_ledger = ReservationLedgerEntry.objects.get(
        allocation=allocation,
        event_type=ledger_event,
    )

    assert reservation.status == terminal_status
    assert not reservation.is_active
    assert allocation.status == allocation_status
    assert allocation.quantity == Decimal("10")
    assert allocation.consumed_quantity == Decimal("4")
    assert allocation.active_quantity == Decimal("0")
    assert allocation.terminal_quantity == Decimal("6")
    assert not allocation.is_active_for_consumption
    assert consumption.quantity == Decimal("4")
    assert terminal_ledger.quantity_delta == Decimal("-6")
    assert terminal_ledger.reserved_balance_after == Decimal("0")
    assert context.balance.physical_quantity == Decimal("6")
    assert context.balance.reserved_quantity == Decimal("0")
    assert line.active_reserved_quantity == Decimal("0")
    assert line.consumed_quantity == Decimal("4")
    assert line.covered_quantity == Decimal("4")
    assert line.shortage_quantity == Decimal("6")
    assert reservation.total_covered_quantity == Decimal("4")
    assert reservation.total_shortage_quantity == Decimal("6")

    if action == "release":
        repeated = release_stock_reservation(
            reservation_id=reservation.pk,
            actor=context.actor,
            expected_version=reservation.version,
            reason="Repetición idempotente",
        )
        assert repeated.already_applied
    elif action == "cancel":
        with transaction.atomic():
            assert (
                cancel_stock_reservation_for_request(
                    commercial_request=context.request,
                    actor=context.actor,
                    reason="Repetición idempotente",
                )
                is None
            )
    else:
        assert expire_stock_reservation(
            reservation=reservation,
            actor=context.actor,
        ).already_applied


def test_top_up_after_consumption_adds_only_shortage_and_keeps_consumed_state(
    inventory_actor,
    consumption_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
    movement_factory,
):
    context = _build_consumed_dispatch(
        actor=inventory_actor,
        verifier=consumption_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        requested="10",
        physical="4",
        dispatched="2",
    )
    initial_allocation = context.allocation
    assert context.reservation.status == StockReservation.Status.PARTIALLY_CONSUMED
    assert initial_allocation.quantity == Decimal("4")
    assert initial_allocation.consumed_quantity == Decimal("2")
    assert initial_allocation.active_quantity == Decimal("2")
    assert context.reservation.total_shortage_quantity == Decimal("6")
    assert context.balance.physical_quantity == Decimal("2")
    assert context.balance.reserved_quantity == Decimal("2")

    receipt = movement_factory(
        StockMovement.MovementType.RECEIPT,
        quantity=Decimal("6"),
        destination_warehouse=inventory_warehouse,
        product=inventory_product,
        reason="Ingreso para top-up posterior al consumo",
    )
    post_stock_movement(receipt, inventory_actor)
    context.balance.refresh_from_db()
    assert context.balance.physical_quantity == Decimal("8")
    assert context.balance.reserved_quantity == Decimal("2")

    topped = top_up_stock_reservation(
        reservation_id=context.reservation.pk,
        actor=inventory_actor,
        expected_version=context.reservation.version,
    )
    reservation = topped.reservation
    allocations = list(
        StockReservationAllocation.objects.filter(reservation_line__reservation=reservation)
        .with_consumed_quantity()
        .order_by("pk")
    )
    context.balance.refresh_from_db()
    summary = reservation_quantity_summary(reservation)

    assert topped.added_quantity == Decimal("6")
    assert reservation.status == StockReservation.Status.PARTIALLY_CONSUMED
    assert len(allocations) == 2
    assert allocations[0].status == StockReservationAllocation.Status.PARTIALLY_CONSUMED
    assert allocations[0].consumed_quantity == Decimal("2")
    assert allocations[0].active_quantity == Decimal("2")
    assert allocations[1].status == StockReservationAllocation.Status.ACTIVE
    assert allocations[1].consumed_quantity == Decimal("0")
    assert allocations[1].active_quantity == Decimal("6")
    assert summary.requested_quantity == Decimal("10")
    assert summary.active_quantity == Decimal("8")
    assert summary.consumed_quantity == Decimal("2")
    assert summary.shortage_quantity == Decimal("0")
    assert reservation.total_covered_quantity == Decimal("10")
    assert reservation.total_shortage_quantity == Decimal("0")
    assert context.balance.physical_quantity == Decimal("8")
    assert context.balance.reserved_quantity == Decimal("8")

    repeated = top_up_stock_reservation(
        reservation_id=reservation.pk,
        actor=inventory_actor,
        expected_version=reservation.version,
    )
    assert repeated.already_applied
    assert repeated.added_quantity == Decimal("0")
    assert (
        StockReservationAllocation.objects.filter(reservation_line__reservation=reservation).count()
        == 2
    )


def test_top_up_without_shortage_is_idempotent_and_consumed_reservation_rejects_top_up(
    partial_consumption_context,
    fully_consumed_context,
):
    partial = partial_consumption_context
    repeated = top_up_stock_reservation(
        reservation_id=partial.reservation.pk,
        actor=partial.actor,
        expected_version=partial.reservation.version,
    )
    assert repeated.already_applied
    assert repeated.reservation.status == StockReservation.Status.PARTIALLY_CONSUMED
    assert repeated.added_quantity == Decimal("0")

    consumed = fully_consumed_context
    with pytest.raises(ValidationError, match="reserva parcial activa"):
        top_up_stock_reservation(
            reservation_id=consumed.reservation.pk,
            actor=consumed.actor,
            expected_version=consumed.reservation.version,
        )


def test_release_guards_blank_reason_future_expiry_and_inconsistent_reserved_balance(
    partial_consumption_context,
):
    context = partial_consumption_context
    with pytest.raises(ValidationError, match="requiere un motivo"):
        release_stock_reservation(
            reservation_id=context.reservation.pk,
            actor=context.actor,
            expected_version=context.reservation.version,
            reason="   ",
        )
    with pytest.raises(ValidationError, match="todavía no ha vencido"):
        expire_stock_reservation(reservation=context.reservation, actor=context.actor)

    StockBalance.objects.filter(pk=context.balance.pk).update(reserved_quantity=Decimal("5"))
    with pytest.raises(ValidationError, match="saldo es inconsistente"):
        release_stock_reservation(
            reservation_id=context.reservation.pk,
            actor=context.actor,
            expected_version=context.reservation.version,
            reason="Debe revertirse por inconsistencia",
        )
    context.reservation.refresh_from_db()
    context.allocation.refresh_from_db()
    context.balance.refresh_from_db()
    assert context.reservation.status == StockReservation.Status.PARTIALLY_CONSUMED
    assert context.allocation.status == StockReservationAllocation.Status.PARTIALLY_CONSUMED
    assert context.balance.reserved_quantity == Decimal("5")
    assert not ReservationLedgerEntry.objects.filter(
        event_type=ReservationLedgerEntry.EventType.RELEASED
    ).exists()


@pytest.mark.django_db(transaction=True)
def test_recalculation_requires_locks_supports_pending_projection_and_rejects_terminal_rows(
    fully_consumed_context,
):
    context = fully_consumed_context
    with pytest.raises(TransactionManagementError, match="transacción activa"):
        recalculate_stock_reservation_allocation_status(context.allocation)
    with pytest.raises(TransactionManagementError, match="transacción activa"):
        recalculate_stock_reservation_status(
            reservation=context.reservation,
            actor=context.actor,
        )

    with transaction.atomic():
        allocation = StockReservationAllocation.objects.select_for_update().get(
            pk=context.allocation.pk
        )
        reservation = StockReservation.objects.select_for_update().get(pk=context.reservation.pk)
        assert (
            recalculate_stock_reservation_allocation_status(allocation).status
            == StockReservationAllocation.Status.CONSUMED
        )
        reservation = recalculate_stock_reservation_status(
            reservation=reservation,
            actor=context.actor,
            has_pending_operations=True,
        )
        assert reservation.status == StockReservation.Status.PARTIALLY_CONSUMED
        reservation = recalculate_stock_reservation_status(
            reservation=reservation,
            actor=context.actor,
            has_pending_operations=False,
        )
        assert reservation.status == StockReservation.Status.CONSUMED

        StockReservationAllocation.objects.filter(pk=allocation.pk).service_update(
            status=StockReservationAllocation.Status.RELEASED
        )
        allocation.refresh_from_db()
        with pytest.raises(ValidationError, match="terminal no puede consumirse"):
            recalculate_stock_reservation_allocation_status(allocation)
        StockReservation.objects.filter(pk=reservation.pk).service_update(
            status=StockReservation.Status.RELEASED
        )
        reservation.refresh_from_db()
        with pytest.raises(ValidationError, match="inmutable"):
            recalculate_stock_reservation_status(
                reservation=reservation,
                actor=context.actor,
            )


def test_consumed_reservation_children_and_ledgers_are_immutable(
    fully_consumed_context,
):
    context = fully_consumed_context
    reservation = StockReservation.objects.get(pk=context.reservation.pk)
    line = reservation.lines.get()
    allocation = line.allocations.get()
    ledger = ReservationLedgerEntry.objects.get(
        allocation=allocation,
        event_type=ReservationLedgerEntry.EventType.CONSUMED,
    )
    consumption = ReservationConsumption.objects.get(allocation=allocation)

    reservation.release_reason = "Intento de cambio terminal"
    reservation._reservation_service_write = True
    with pytest.raises(ValidationError, match="terminal es inmutable"):
        reservation.save(update_fields=("release_reason",))
    with pytest.raises(ValidationError, match="mediante servicios"):
        StockReservation.objects.filter(pk=reservation.pk).update(version=99)
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        reservation.delete()

    allocation.status = StockReservationAllocation.Status.ACTIVE
    with pytest.raises(ValidationError, match="mediante servicios"):
        allocation.save(update_fields=("status",))
    with pytest.raises(ValidationError, match="mediante servicios"):
        StockReservationAllocation.objects.filter(pk=allocation.pk).update(status="ACTIVE")
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        allocation.delete()

    with pytest.raises(ValidationError, match="inmutables"):
        line.save()
    with pytest.raises(ValidationError, match="inmutable"):
        line.delete()
    with pytest.raises(ValidationError, match="inmutable"):
        line.__class__.objects.filter(pk=line.pk).update(line_number=99)

    with pytest.raises(ValidationError, match="inmutable"):
        ledger.save()
    with pytest.raises(ValidationError, match="inmutable"):
        ledger.delete()
    with pytest.raises(ValidationError, match="inmutable"):
        ReservationLedgerEntry.objects.filter(pk=ledger.pk).update(reason="Cambio")

    consumption.quantity = Decimal("1")
    with pytest.raises(ValidationError, match="inmutables"):
        consumption.save()
    with pytest.raises(ValidationError, match="inmutables"):
        consumption.delete()
    with pytest.raises(ValidationError, match="mediante servicios"):
        ReservationConsumption.objects.filter(pk=consumption.pk).update(quantity=Decimal("1"))
