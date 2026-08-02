from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.db import close_old_connections, connections
from django.utils import timezone

from apps.audit.models import FulfillmentAuditEvent
from apps.fulfillment.models import FulfillmentOrder, Package, PickingList
from apps.fulfillment.services import (
    PickingOperationResult,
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
from apps.inventory.models import StockBalance, StockLedgerEntry, StockMovement, StockMovementLine
from apps.inventory.services import post_quality_change_movement, post_stock_movement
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
    create_stock_reservation,
    expire_stock_reservation,
    release_stock_reservation,
    top_up_stock_reservation,
)
from apps.shipping.models import ReservationConsumption, Shipment
from apps.shipping.services import (
    DispatchResult,
    ShipmentOperationResult,
    confirm_shipment_delivery,
    create_shipment,
    dispatch_shipment,
    prepare_shipment_from_packages,
)
from apps.traceability.models import QualityStatus
from apps.warehouses.models import WarehouseUserAccess
from apps.warehouses.services import (
    WarehouseAccessConcurrencyError,
    update_warehouse_user_access,
)

pytestmark = pytest.mark.django_db(transaction=True)


@dataclass
class ReadyShipmentContext:
    reservation: StockReservation
    allocation: StockReservationAllocation
    fulfillment: FulfillmentOrder
    packages: list[Package]
    shipment: Shipment
    balance: StockBalance


@pytest.fixture
def concurrency_verifier(django_user_model):
    return django_user_model.objects.create_superuser(
        username="concurrency-verifier",
        email="concurrency-verifier@example.invalid",
        password="TestPass!2468",
    )


def _approve_request(request, actor):
    submit_commercial_request(
        request_id=request.pk,
        actor=actor,
        expected_version=request.version,
    )
    start_commercial_request_review(
        request_id=request.pk,
        actor=actor,
        expected_version=2,
    )
    return approve_commercial_request(
        request_id=request.pk,
        actor=actor,
        expected_version=3,
    ).request


def _build_ready_shipment(
    *,
    actor,
    verifier,
    order_request_factory,
    product,
    warehouse,
    requested="5",
    physical="100",
    package_quantities=None,
    selected_package_indexes=None,
    allow_partial_dispatch=False,
    allow_partial_reservation=False,
    batch=None,
) -> ReadyShipmentContext:
    requested_quantity = Decimal(requested)
    warehouse.allows_commercial_reservations = True
    warehouse.save(update_fields=("allows_commercial_reservations",))
    balance = StockBalance.objects.create(
        product=product,
        warehouse=warehouse,
        batch=batch,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal(physical),
    )
    request = _approve_request(
        order_request_factory(
            actor=actor,
            advisor=actor,
            product=product,
            quantity=requested_quantity,
        ),
        actor,
    )
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=actor,
        expected_request_version=request.version,
        preferred_warehouse_id=warehouse.pk,
        allow_cross_warehouse=False,
        allow_partial=allow_partial_reservation,
    ).reservation
    fulfillment = release_request_to_warehouse(
        commercial_request_id=request.pk,
        actor=actor,
        expected_request_version=request.version,
        allow_partial_reservation=allow_partial_reservation,
        partial_reason=(
            "Atención parcial preparada para la prueba concurrente"
            if allow_partial_reservation
            else ""
        ),
    ).fulfillment_order
    picking = fulfillment.picking_lists.get()
    picking = start_picking(
        picking_list_id=picking.pk,
        actor=actor,
        expected_version=picking.version,
    ).picking_list
    picking_line = picking.lines.get()
    picked_quantity = picking_line.reserved_quantity_snapshot
    picking = record_picked_quantity(
        picking_line_id=picking_line.pk,
        quantity=picked_quantity,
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
        verification_notes="Conteo conforme para prueba concurrente",
    )
    fulfillment.refresh_from_db()

    quantities = [Decimal(item) for item in (package_quantities or [picked_quantity])]
    packages = []
    for index, quantity in enumerate(quantities, start=1):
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
            quantity=quantity,
            actor=actor,
            expected_version=package.version,
        ).package
        package = seal_package(
            package_id=package.pk,
            actor=actor,
            expected_version=package.version,
            seal_number=f"CONC-{index:03d}",
        ).package
        packages.append(package)

    if sum(quantities, Decimal("0")) == picked_quantity:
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
        allow_partial_dispatch=allow_partial_dispatch,
        partial_dispatch_reason=(
            "Despacho parcial autorizado para prueba concurrente" if allow_partial_dispatch else ""
        ),
        driver_name="Operador concurrente",
        vehicle_plate="TST-008",
    )
    selected = (
        packages
        if selected_package_indexes is None
        else [packages[index] for index in selected_package_indexes]
    )
    shipment = prepare_shipment_from_packages(
        shipment_id=shipment.pk,
        package_ids=[item.pk for item in selected],
        actor=actor,
        expected_version=shipment.version,
    ).shipment
    reservation.refresh_from_db()
    balance.refresh_from_db()
    return ReadyShipmentContext(
        reservation=reservation,
        allocation=reservation.lines.get().allocations.get(),
        fulfillment=fulfillment,
        packages=packages,
        shipment=shipment,
        balance=balance,
    )


def _prepare_second_partial_shipment(*, context, actor, warehouse, package_index):
    context.fulfillment.refresh_from_db()
    shipment = create_shipment(
        fulfillment_order_id=context.fulfillment.pk,
        actor=actor,
        origin_warehouse=warehouse,
        shipment_type=Shipment.ShipmentType.COMPANY_VEHICLE,
        allow_partial_dispatch=True,
        partial_dispatch_reason="Segundo tramo concurrente autorizado",
        driver_name="Segundo operador concurrente",
        vehicle_plate="TST-009",
    )
    return prepare_shipment_from_packages(
        shipment_id=shipment.pk,
        package_ids=[context.packages[package_index].pk],
        actor=actor,
        expected_version=shipment.version,
    ).shipment


def _prepared_picking(
    *, inventory_actor, inventory_product, inventory_warehouse, order_request_factory
):
    inventory_warehouse.allows_commercial_reservations = True
    inventory_warehouse.save(update_fields=("allows_commercial_reservations",))
    StockBalance.objects.create(
        product=inventory_product,
        warehouse=inventory_warehouse,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("3"),
    )
    request = _approve_request(
        order_request_factory(
            actor=inventory_actor,
            advisor=inventory_actor,
            quantity=Decimal("3"),
        ),
        inventory_actor,
    )
    create_stock_reservation(
        commercial_request_id=request.pk,
        actor=inventory_actor,
        expected_request_version=request.version,
    )
    fulfillment = release_request_to_warehouse(
        commercial_request_id=request.pk,
        actor=inventory_actor,
        expected_request_version=request.version,
    ).fulfillment_order
    picking = fulfillment.picking_lists.get()
    return start_picking(
        picking_list_id=picking.pk,
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list


def _parallel(barrier, workers):
    def run(worker):
        connections.close_all()
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            return worker()
        except Exception as exc:  # surfaced to assertions without hiding either race outcome
            return exc
        finally:
            close_old_connections()
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(workers)) as executor:
        futures = [executor.submit(run, worker) for worker in workers]
        return [future.result(timeout=30) for future in futures]


def _dispatch_worker(*, user_model, actor_id, shipment_id, expected_version):
    def dispatch():
        actor = user_model.objects.get(pk=actor_id)
        return dispatch_shipment(
            shipment_id=shipment_id,
            actor=actor,
            expected_version=expected_version,
        )

    return dispatch


def _consumed_quantity(allocation):
    return sum(
        ReservationConsumption.objects.filter(allocation=allocation).values_list(
            "quantity", flat=True
        ),
        Decimal("0"),
    )


def test_two_dispatches_of_the_same_shipment_are_idempotent(
    django_user_model,
    inventory_actor,
    concurrency_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=concurrency_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        physical="10",
    )
    worker = _dispatch_worker(
        user_model=django_user_model,
        actor_id=inventory_actor.pk,
        shipment_id=context.shipment.pk,
        expected_version=context.shipment.version,
    )

    results = _parallel(Barrier(2), (worker, worker))

    assert all(isinstance(result, DispatchResult) for result in results)
    assert sum(result.already_dispatched for result in results) == 1
    context.balance.refresh_from_db()
    context.shipment.refresh_from_db()
    assert context.shipment.status == Shipment.Status.DISPATCHED
    assert context.balance.physical_quantity == Decimal("5")
    assert context.balance.reserved_quantity == Decimal("0")
    assert StockMovement.objects.count() == 1
    assert StockLedgerEntry.objects.count() == 1
    assert ReservationConsumption.objects.count() == 1
    assert _consumed_quantity(context.allocation) == Decimal("5")


def test_two_shipments_consuming_the_same_allocation_are_serialized(
    django_user_model,
    inventory_actor,
    concurrency_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=concurrency_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        requested="5",
        physical="5",
        package_quantities=["2", "3"],
        selected_package_indexes=[0],
        allow_partial_dispatch=True,
    )
    second = _prepare_second_partial_shipment(
        context=context,
        actor=inventory_actor,
        warehouse=inventory_warehouse,
        package_index=1,
    )
    workers = tuple(
        _dispatch_worker(
            user_model=django_user_model,
            actor_id=inventory_actor.pk,
            shipment_id=shipment.pk,
            expected_version=shipment.version,
        )
        for shipment in (context.shipment, second)
    )

    results = _parallel(Barrier(2), workers)

    assert all(isinstance(result, DispatchResult) for result in results)
    context.balance.refresh_from_db()
    context.allocation.refresh_from_db()
    assert context.balance.physical_quantity == Decimal("0")
    assert context.balance.reserved_quantity == Decimal("0")
    assert context.allocation.status == StockReservationAllocation.Status.CONSUMED
    assert _consumed_quantity(context.allocation) == context.allocation.quantity == Decimal("5")
    assert ReservationConsumption.objects.filter(allocation=context.allocation).count() == 2


def test_dispatch_and_release_never_decrement_the_reservation_twice(
    django_user_model,
    inventory_actor,
    concurrency_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=concurrency_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        physical="10",
    )
    actor_id = inventory_actor.pk

    def release():
        actor = django_user_model.objects.get(pk=actor_id)
        return release_stock_reservation(
            reservation_id=context.reservation.pk,
            actor=actor,
            expected_version=context.reservation.version,
            reason="Liberación concurrente controlada",
        )

    results = _parallel(
        Barrier(2),
        (
            _dispatch_worker(
                user_model=django_user_model,
                actor_id=actor_id,
                shipment_id=context.shipment.pk,
                expected_version=context.shipment.version,
            ),
            release,
        ),
    )

    assert sum(not isinstance(result, Exception) for result in results) == 1
    context.balance.refresh_from_db()
    context.reservation.refresh_from_db()
    consumed = _consumed_quantity(context.allocation)
    assert consumed in {Decimal("0"), Decimal("5")}
    assert context.balance.physical_quantity == Decimal("10") - consumed
    assert context.balance.reserved_quantity == Decimal("0")
    assert context.reservation.status in {
        StockReservation.Status.CONSUMED,
        StockReservation.Status.RELEASED,
    }
    assert ReservationLedgerEntry.objects.filter(quantity_delta__lt=0).count() == 1


def test_dispatch_and_expiration_preserve_one_terminal_outcome(
    django_user_model,
    inventory_actor,
    concurrency_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=concurrency_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        physical="10",
    )
    StockReservation.objects.filter(pk=context.reservation.pk).service_update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    actor_id = inventory_actor.pk

    def expire():
        actor = django_user_model.objects.get(pk=actor_id)
        reservation = StockReservation.objects.get(pk=context.reservation.pk)
        return expire_stock_reservation(reservation=reservation, actor=actor)

    results = _parallel(
        Barrier(2),
        (
            _dispatch_worker(
                user_model=django_user_model,
                actor_id=actor_id,
                shipment_id=context.shipment.pk,
                expected_version=context.shipment.version,
            ),
            expire,
        ),
    )

    assert any(not isinstance(result, Exception) for result in results)
    context.balance.refresh_from_db()
    context.reservation.refresh_from_db()
    consumed = _consumed_quantity(context.allocation)
    assert consumed in {Decimal("0"), Decimal("5")}
    assert context.balance.physical_quantity == Decimal("10") - consumed
    assert context.balance.reserved_quantity == Decimal("0")
    assert context.reservation.status in {
        StockReservation.Status.CONSUMED,
        StockReservation.Status.EXPIRED,
    }
    assert ReservationLedgerEntry.objects.filter(quantity_delta__lt=0).count() == 1


def test_dispatch_and_top_up_do_not_reserve_consumed_quantity_again(
    django_user_model,
    inventory_actor,
    concurrency_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=concurrency_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        requested="5",
        physical="2",
        allow_partial_dispatch=True,
        allow_partial_reservation=True,
    )
    StockBalance.objects.filter(pk=context.balance.pk).update(physical_quantity=Decimal("5"))
    actor_id = inventory_actor.pk

    def top_up():
        actor = django_user_model.objects.get(pk=actor_id)
        return top_up_stock_reservation(
            reservation_id=context.reservation.pk,
            actor=actor,
            expected_version=context.reservation.version,
        )

    results = _parallel(
        Barrier(2),
        (
            _dispatch_worker(
                user_model=django_user_model,
                actor_id=actor_id,
                shipment_id=context.shipment.pk,
                expected_version=context.shipment.version,
            ),
            top_up,
        ),
    )

    assert sum(isinstance(result, DispatchResult) for result in results) == 1
    context.balance.refresh_from_db()
    context.reservation.refresh_from_db()
    allocations = context.reservation.lines.get().allocations.all()
    assert _consumed_quantity(context.allocation) == Decimal("2")
    assert sum((item.quantity for item in allocations), Decimal("0")) in {
        Decimal("2"),
        Decimal("5"),
    }
    assert context.balance.physical_quantity == Decimal("3")
    assert context.balance.reserved_quantity in {Decimal("0"), Decimal("3")}
    assert Decimal("0") <= context.balance.reserved_quantity <= context.balance.physical_quantity
    assert context.reservation.total_covered_quantity <= Decimal("5")


def test_dispatch_and_negative_adjustment_preserve_nonnegative_balances(
    django_user_model,
    inventory_actor,
    concurrency_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=concurrency_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        physical="10",
    )
    adjustment = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.ADJUSTMENT_OUT,
        reason="Ajuste negativo concurrente autorizado",
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    StockMovementLine.objects.create(
        movement=adjustment,
        line_number=1,
        product=inventory_product,
        quantity=Decimal("5"),
        source_warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.RELEASED,
    )
    actor_id = inventory_actor.pk

    def post_adjustment():
        actor = django_user_model.objects.get(pk=actor_id)
        return post_stock_movement(adjustment.pk, actor)

    results = _parallel(
        Barrier(2),
        (
            _dispatch_worker(
                user_model=django_user_model,
                actor_id=actor_id,
                shipment_id=context.shipment.pk,
                expected_version=context.shipment.version,
            ),
            post_adjustment,
        ),
    )

    assert all(not isinstance(result, Exception) for result in results), [
        repr(result) for result in results
    ]
    context.balance.refresh_from_db()
    assert context.balance.physical_quantity == Decimal("0")
    assert context.balance.reserved_quantity == Decimal("0")
    assert _consumed_quantity(context.allocation) == Decimal("5")
    assert StockMovement.objects.filter(status=StockMovement.Status.POSTED).count() == 2


def test_dispatch_and_transfer_serialize_the_shared_source_balance(
    django_user_model,
    inventory_actor,
    concurrency_verifier,
    inventory_product,
    inventory_warehouse,
    second_inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=concurrency_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        physical="10",
    )
    transfer = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.TRANSFER,
        reason="Transferencia concurrente de stock libre",
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    StockMovementLine.objects.create(
        movement=transfer,
        line_number=1,
        product=inventory_product,
        quantity=Decimal("5"),
        source_warehouse=inventory_warehouse,
        destination_warehouse=second_inventory_warehouse,
        source_quality_status=QualityStatus.RELEASED,
        destination_quality_status=QualityStatus.RELEASED,
    )
    actor_id = inventory_actor.pk

    def post_transfer():
        actor = django_user_model.objects.get(pk=actor_id)
        return post_stock_movement(transfer.pk, actor)

    results = _parallel(
        Barrier(2),
        (
            _dispatch_worker(
                user_model=django_user_model,
                actor_id=actor_id,
                shipment_id=context.shipment.pk,
                expected_version=context.shipment.version,
            ),
            post_transfer,
        ),
    )

    assert all(not isinstance(result, Exception) for result in results), [
        repr(result) for result in results
    ]
    context.balance.refresh_from_db()
    destination = StockBalance.objects.get(
        product=inventory_product,
        warehouse=second_inventory_warehouse,
        quality_status=QualityStatus.RELEASED,
    )
    assert context.balance.physical_quantity == Decimal("0")
    assert context.balance.reserved_quantity == Decimal("0")
    assert destination.physical_quantity == Decimal("5")
    assert _consumed_quantity(context.allocation) == Decimal("5")


def test_dispatch_and_quality_change_serialize_released_stock(
    django_user_model,
    inventory_actor,
    concurrency_verifier,
    batch_product,
    active_batch,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=concurrency_verifier,
        order_request_factory=order_request_factory,
        product=batch_product,
        warehouse=inventory_warehouse,
        physical="10",
        batch=active_batch,
    )
    quality_change = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.QUALITY_CHANGE,
        reason="Cambio de calidad concurrente",
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    StockMovementLine.objects.create(
        movement=quality_change,
        line_number=1,
        product=batch_product,
        batch=active_batch,
        quantity=Decimal("5"),
        source_warehouse=inventory_warehouse,
        destination_warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.RELEASED,
        destination_quality_status=QualityStatus.QUARANTINE,
    )
    actor_id = inventory_actor.pk

    def post_quality_change():
        actor = django_user_model.objects.get(pk=actor_id)
        return post_quality_change_movement(quality_change.pk, actor)

    results = _parallel(
        Barrier(2),
        (
            _dispatch_worker(
                user_model=django_user_model,
                actor_id=actor_id,
                shipment_id=context.shipment.pk,
                expected_version=context.shipment.version,
            ),
            post_quality_change,
        ),
    )

    assert all(not isinstance(result, Exception) for result in results), [
        repr(result) for result in results
    ]
    context.balance.refresh_from_db()
    quarantine = StockBalance.objects.get(
        product=batch_product,
        warehouse=inventory_warehouse,
        batch=active_batch,
        quality_status=QualityStatus.QUARANTINE,
    )
    assert context.balance.physical_quantity == Decimal("0")
    assert context.balance.reserved_quantity == Decimal("0")
    assert quarantine.physical_quantity == quarantine.blocked_quantity == Decimal("5")
    assert _consumed_quantity(context.allocation) == Decimal("5")


def test_two_operators_cannot_overwrite_the_same_picking_line(
    django_user_model,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    picking = _prepared_picking(
        inventory_actor=inventory_actor,
        inventory_product=inventory_product,
        inventory_warehouse=inventory_warehouse,
        order_request_factory=order_request_factory,
    )
    second_operator = django_user_model.objects.create_superuser(
        username="parallel-picker-2",
        email="parallel-picker-2@example.invalid",
        password="TestPass!2468",
    )
    line = picking.lines.get()
    expected_version = picking.version
    barrier = Barrier(2)

    def record(actor_id):
        def worker():
            actor = django_user_model.objects.get(pk=actor_id)
            return record_picked_quantity(
                picking_line_id=line.pk,
                quantity=Decimal("3"),
                actor=actor,
                expected_version=expected_version,
            )

        return worker

    results = _parallel(barrier, (record(inventory_actor.pk), record(second_operator.pk)))

    assert sum(isinstance(result, PickingOperationResult) for result in results) == 1
    assert sum(isinstance(result, PermissionDenied) for result in results) == 1
    line.refresh_from_db()
    picking.refresh_from_db()
    assert line.picked_quantity == Decimal("3")
    assert line.picked_by_id == inventory_actor.pk
    assert picking.version == expected_version + 1
    assert (
        FulfillmentAuditEvent.objects.filter(
            event_type=FulfillmentAuditEvent.EventType.ITEM_PICKED,
            picking_list=picking,
        ).count()
        == 1
    )


def test_two_verifiers_produce_one_verification_transition(
    django_user_model,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    picking = _prepared_picking(
        inventory_actor=inventory_actor,
        inventory_product=inventory_product,
        inventory_warehouse=inventory_warehouse,
        order_request_factory=order_request_factory,
    )
    line = picking.lines.get()
    picking = record_picked_quantity(
        picking_line_id=line.pk,
        quantity=Decimal("3"),
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    picking = complete_picking(
        picking_list_id=picking.pk,
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    first = django_user_model.objects.create_superuser(
        username="parallel-verifier-1",
        email="parallel-verifier-1@example.invalid",
        password="TestPass!2468",
    )
    second = django_user_model.objects.create_superuser(
        username="parallel-verifier-2",
        email="parallel-verifier-2@example.invalid",
        password="TestPass!2468",
    )
    expected_version = picking.version
    barrier = Barrier(2)

    def verify(actor_id):
        def worker():
            actor = django_user_model.objects.get(pk=actor_id)
            return verify_picking(
                picking_list_id=picking.pk,
                actor=actor,
                expected_version=expected_version,
            )

        return worker

    results = _parallel(barrier, (verify(first.pk), verify(second.pk)))

    assert all(isinstance(result, PickingOperationResult) for result in results)
    assert sum(result.already_applied for result in results) == 1
    picking.refresh_from_db()
    assert picking.status == PickingList.Status.VERIFIED
    assert picking.verified_by_id in {first.pk, second.pk}
    assert (
        FulfillmentAuditEvent.objects.filter(
            event_type=FulfillmentAuditEvent.EventType.PICKING_VERIFIED,
            picking_list=picking,
        ).count()
        == 1
    )


def test_two_partial_shipments_finish_without_double_consumption(
    django_user_model,
    inventory_actor,
    concurrency_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=concurrency_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        requested="10",
        physical="100",
        package_quantities=["4", "6"],
        selected_package_indexes=[0],
        allow_partial_dispatch=True,
    )
    second = _prepare_second_partial_shipment(
        context=context,
        actor=inventory_actor,
        warehouse=inventory_warehouse,
        package_index=1,
    )
    results = _parallel(
        Barrier(2),
        tuple(
            _dispatch_worker(
                user_model=django_user_model,
                actor_id=inventory_actor.pk,
                shipment_id=shipment.pk,
                expected_version=shipment.version,
            )
            for shipment in (context.shipment, second)
        ),
    )

    assert all(isinstance(result, DispatchResult) for result in results)
    context.balance.refresh_from_db()
    context.reservation.refresh_from_db()
    context.fulfillment.refresh_from_db()
    assert context.balance.physical_quantity == Decimal("90")
    assert context.balance.reserved_quantity == Decimal("0")
    assert context.reservation.status == StockReservation.Status.CONSUMED
    assert context.fulfillment.status == FulfillmentOrder.Status.DISPATCHED
    assert _consumed_quantity(context.allocation) == Decimal("10")
    assert ReservationConsumption.objects.count() == 2
    assert StockMovement.objects.filter(status=StockMovement.Status.POSTED).count() == 2


def test_two_delivery_confirmations_are_idempotent(
    django_user_model,
    inventory_actor,
    concurrency_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=concurrency_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        physical="10",
    )
    dispatch = dispatch_shipment(
        shipment_id=context.shipment.pk,
        actor=inventory_actor,
        expected_version=context.shipment.version,
    )
    expected_version = dispatch.shipment.version
    context.balance.refresh_from_db()
    baseline = (context.balance.physical_quantity, context.balance.reserved_quantity)

    def deliver():
        actor = django_user_model.objects.get(pk=inventory_actor.pk)
        return confirm_shipment_delivery(
            shipment_id=context.shipment.pk,
            actor=actor,
            expected_version=expected_version,
            received_by_name="Receptor de concurrencia",
            delivery_notes="Entrega confirmada una sola vez",
        )

    results = _parallel(Barrier(2), (deliver, deliver))

    assert all(isinstance(result, ShipmentOperationResult) for result in results)
    assert sum(result.already_applied for result in results) == 1
    context.shipment.refresh_from_db()
    context.balance.refresh_from_db()
    assert context.shipment.status == Shipment.Status.DELIVERED
    assert (context.balance.physical_quantity, context.balance.reserved_quantity) == baseline
    assert (
        FulfillmentAuditEvent.objects.filter(
            event_type=FulfillmentAuditEvent.EventType.DELIVERY_CONFIRMED,
            shipment=context.shipment,
        ).count()
        == 1
    )


def test_unauthorized_warehouse_operation_cannot_race_a_valid_dispatch(
    django_user_model,
    inventory_actor,
    concurrency_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=concurrency_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        physical="10",
    )
    unauthorized = django_user_model.objects.create_user(
        username="dispatch-without-warehouse",
        email="dispatch-without-warehouse@example.invalid",
        password="TestPass!2468",
    )
    unauthorized.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="shipping",
            codename="dispatch_shipment",
        )
    )
    workers = tuple(
        _dispatch_worker(
            user_model=django_user_model,
            actor_id=actor_id,
            shipment_id=context.shipment.pk,
            expected_version=context.shipment.version,
        )
        for actor_id in (inventory_actor.pk, unauthorized.pk)
    )

    results = _parallel(Barrier(2), workers)

    assert sum(isinstance(result, DispatchResult) for result in results) == 1
    assert sum(isinstance(result, PermissionDenied) for result in results) == 1
    context.balance.refresh_from_db()
    assert context.balance.physical_quantity == Decimal("5")
    assert context.balance.reserved_quantity == Decimal("0")
    assert ReservationConsumption.objects.count() == 1
    assert StockMovement.objects.count() == 1


def test_concurrent_warehouse_access_changes_accept_one_version(
    django_user_model,
    inventory_actor,
    inventory_warehouse,
):
    second_admin = django_user_model.objects.create_superuser(
        username="acl-parallel-admin-2",
        email="acl-parallel-admin-2@example.invalid",
        password="TestPass!2468",
    )
    target = django_user_model.objects.create_user(
        username="acl-parallel-target",
        email="acl-parallel-target@example.invalid",
        password="TestPass!2468",
    )
    access = WarehouseUserAccess(
        user=target,
        warehouse=inventory_warehouse,
        access_level=WarehouseUserAccess.AccessLevel.VIEW,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    access.full_clean()
    access._warehouse_access_service_write = True
    access.save(force_insert=True)

    def update(actor_id, level):
        def worker():
            actor = django_user_model.objects.get(pk=actor_id)
            return update_warehouse_user_access(
                actor=actor,
                access_id=access.pk,
                access_level=level,
                expected_version=1,
            )

        return worker

    results = _parallel(
        Barrier(2),
        (
            update(inventory_actor.pk, WarehouseUserAccess.AccessLevel.OPERATE),
            update(second_admin.pk, WarehouseUserAccess.AccessLevel.MANAGE),
        ),
    )

    assert sum(isinstance(result, WarehouseUserAccess) for result in results) == 1
    assert sum(isinstance(result, WarehouseAccessConcurrencyError) for result in results) == 1
    access.refresh_from_db()
    assert access.version == 2
    assert access.access_level in {
        WarehouseUserAccess.AccessLevel.OPERATE,
        WarehouseUserAccess.AccessLevel.MANAGE,
    }
