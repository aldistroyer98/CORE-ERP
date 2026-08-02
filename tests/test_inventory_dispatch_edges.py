from dataclasses import dataclass
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.audit.models import InventoryAuditEvent
from apps.fulfillment.models import Package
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
from apps.inventory.dispatch import ReservedDispatchResult, post_reserved_dispatch
from apps.inventory.models import StockBalance, StockLedgerEntry, StockMovement, StockMovementLine
from apps.orders.services import (
    approve_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
)
from apps.reservations.models import StockReservationAllocation
from apps.reservations.services import create_stock_reservation
from apps.shipping.models import Shipment, ShipmentLine
from apps.shipping.services import create_shipment, prepare_shipment_from_packages
from apps.traceability.models import QualityStatus

pytestmark = pytest.mark.django_db


@dataclass
class DispatchContext:
    shipment: Shipment
    lines: list[ShipmentLine]
    balance: StockBalance
    allocation: StockReservationAllocation


def _approve(request, actor):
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


def _build_ready_dispatch(
    *,
    actor,
    verifier,
    order_request_factory,
    product,
    warehouse,
    location,
) -> DispatchContext:
    warehouse.allows_commercial_reservations = True
    warehouse.save(update_fields=("allows_commercial_reservations", "updated_at"))
    balance = StockBalance.objects.create(
        product=product,
        warehouse=warehouse,
        location=location,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("10"),
    )
    request = _approve(
        order_request_factory(
            actor=actor,
            advisor=actor,
            product=product,
            quantity=Decimal("5"),
        ),
        actor,
    )
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=actor,
        expected_request_version=request.version,
        preferred_warehouse_id=warehouse.pk,
        allow_cross_warehouse=False,
    ).reservation
    fulfillment = release_request_to_warehouse(
        commercial_request_id=request.pk,
        actor=actor,
        expected_request_version=request.version,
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
        quantity=Decimal("5"),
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
    )
    fulfillment.refresh_from_db()
    picking_line.refresh_from_db()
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
        quantity=Decimal("5"),
        actor=actor,
        expected_version=package.version,
    ).package
    package = seal_package(
        package_id=package.pk,
        actor=actor,
        expected_version=package.version,
        seal_number="DISPATCH-EDGE",
    ).package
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
        driver_name="Operador de bordes",
        dispatch_guide_reference="EDGE-GUIDE-001",
    )
    shipment = prepare_shipment_from_packages(
        shipment_id=shipment.pk,
        package_ids=[package.pk],
        actor=actor,
        expected_version=shipment.version,
    ).shipment
    allocation = reservation.lines.get().allocations.get()
    allocation = StockReservationAllocation.objects.select_related("reservation_line").get(
        pk=allocation.pk
    )
    balance.refresh_from_db()
    return DispatchContext(
        shipment=shipment,
        lines=list(shipment.lines.all()),
        balance=balance,
        allocation=allocation,
    )


def _post(
    context: DispatchContext,
    *,
    shipment=None,
    lines=None,
    balances=None,
    allocations=None,
    actor,
) -> ReservedDispatchResult:
    return post_reserved_dispatch(
        shipment=context.shipment if shipment is None else shipment,
        shipment_lines=context.lines if lines is None else lines,
        balances_by_id=({context.balance.pk: context.balance} if balances is None else balances),
        allocations_by_id=(
            {context.allocation.pk: context.allocation} if allocations is None else allocations
        ),
        actor=actor,
    )


@pytest.fixture
def dispatch_verifier(django_user_model):
    return django_user_model.objects.create_superuser(
        username="dispatch-edge-verifier",
        email="dispatch-edge-verifier@example.invalid",
        password="TestPass!2468",
    )


@pytest.fixture
def ready_dispatch_context(
    inventory_actor,
    dispatch_verifier,
    inventory_product,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
):
    return _build_ready_dispatch(
        actor=inventory_actor,
        verifier=dispatch_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
    )


@pytest.mark.django_db(transaction=True)
def test_reserved_dispatch_requires_an_explicit_atomic_transaction(
    ready_dispatch_context,
    inventory_actor,
):
    assert not transaction.get_connection().in_atomic_block

    with pytest.raises(RuntimeError, match="transacci"):
        _post(ready_dispatch_context, actor=inventory_actor)

    assert not StockMovement.objects.exists()


@pytest.mark.parametrize("invalid_shipment", ("missing", "draft"))
def test_reserved_dispatch_requires_a_ready_shipment(
    ready_dispatch_context,
    inventory_actor,
    invalid_shipment,
):
    if invalid_shipment == "missing":
        shipment = None
        expected = "Shipment validado"
    else:
        shipment = ready_dispatch_context.shipment
        shipment.status = Shipment.Status.DRAFT
        expected = "READY"

    with pytest.raises(ValidationError, match=expected):
        with transaction.atomic():
            post_reserved_dispatch(
                shipment=shipment,
                shipment_lines=ready_dispatch_context.lines,
                balances_by_id={ready_dispatch_context.balance.pk: ready_dispatch_context.balance},
                allocations_by_id={
                    ready_dispatch_context.allocation.pk: ready_dispatch_context.allocation
                },
                actor=inventory_actor,
            )
    assert not StockMovement.objects.exists()


def test_reserved_dispatch_rejects_an_empty_preparation(
    ready_dispatch_context,
    inventory_actor,
):
    with pytest.raises(ValidationError, match="l.neas preparadas"):
        with transaction.atomic():
            _post(ready_dispatch_context, lines=[], actor=inventory_actor)


@pytest.mark.parametrize("missing_map", ("allocation", "balance"))
def test_reserved_dispatch_requires_locked_allocation_and_balance_maps(
    ready_dispatch_context,
    inventory_actor,
    missing_map,
):
    options = {"allocations": {}} if missing_map == "allocation" else {"balances": {}}

    with pytest.raises(ValidationError, match="asignaci.n y saldo bloqueados"):
        with transaction.atomic():
            _post(ready_dispatch_context, actor=inventory_actor, **options)


@pytest.mark.parametrize(
    ("corruption", "expected"),
    (
        ("foreign_reservation", "otra reserva"),
        ("foreign_shipment", "otro Shipment"),
        ("nonpositive", "positiva"),
        ("dimension", "dimensiones"),
        ("line_quality", "dimensiones"),
    ),
)
def test_reserved_dispatch_validates_line_ownership_quantity_and_dimensions(
    ready_dispatch_context,
    inventory_actor,
    corruption,
    expected,
):
    line = ready_dispatch_context.lines[0]
    if corruption == "foreign_reservation":
        ready_dispatch_context.allocation.reservation_line.reservation_id += 10_000
    elif corruption == "foreign_shipment":
        line.shipment_id += 10_000
    elif corruption == "nonpositive":
        line.quantity = Decimal("0")
    elif corruption == "dimension":
        line.product_id += 10_000
    else:
        line.quality_status = QualityStatus.QUARANTINE

    with pytest.raises(ValidationError, match=expected):
        with transaction.atomic():
            _post(ready_dispatch_context, actor=inventory_actor)
    assert not StockMovement.objects.exists()


def test_reserved_dispatch_aggregates_lines_before_checking_active_allocation(
    ready_dispatch_context,
    inventory_actor,
):
    line = ready_dispatch_context.lines[0]

    with pytest.raises(ValidationError, match="remanente activo"):
        with transaction.atomic():
            _post(ready_dispatch_context, lines=[line, line], actor=inventory_actor)


@pytest.mark.parametrize(
    ("corruption", "expected"),
    (
        ("balance_quality", "stock liberado"),
        ("blocked", "stock liberado"),
        ("physical", "f.sico"),
        ("reserved", "reservado"),
        ("incoherent", "negativa o incoherente"),
    ),
)
def test_reserved_dispatch_validates_balance_state_and_quantities(
    ready_dispatch_context,
    inventory_actor,
    corruption,
    expected,
):
    balance = ready_dispatch_context.balance
    if corruption == "balance_quality":
        balance.quality_status = QualityStatus.QUARANTINE
    elif corruption == "blocked":
        balance.blocked_quantity = Decimal("1")
    elif corruption == "physical":
        balance.physical_quantity = Decimal("4")
    elif corruption == "reserved":
        balance.reserved_quantity = Decimal("4")
    else:
        balance.physical_quantity = Decimal("5")
        balance.reserved_quantity = Decimal("6")

    with pytest.raises(ValidationError, match=expected):
        with transaction.atomic():
            _post(ready_dispatch_context, actor=inventory_actor)
    assert not StockMovement.objects.exists()


def test_reserved_dispatch_posts_physical_and_reserved_stock_atomically(
    ready_dispatch_context,
    inventory_actor,
):
    line = ready_dispatch_context.lines[0]

    with transaction.atomic():
        result = _post(ready_dispatch_context, actor=inventory_actor)

    ready_dispatch_context.balance.refresh_from_db()
    movement = StockMovement.objects.get(pk=result.movement.pk)
    movement_line = StockMovementLine.objects.get(movement=movement)
    ledger = StockLedgerEntry.objects.get(movement=movement)

    assert movement.status == StockMovement.Status.POSTED
    assert movement.movement_type == StockMovement.MovementType.ISSUE
    assert movement.reference_number == ready_dispatch_context.shipment.shipment_number
    assert movement.external_reference == "EDGE-GUIDE-001"
    assert movement_line.quantity == Decimal("5")
    assert result.movement_lines_by_shipment_line == {line.pk: movement_line}
    assert result.reserved_balance_after == {ready_dispatch_context.balance.pk: Decimal("0")}
    assert ledger.quantity_delta == Decimal("-5")
    assert ledger.balance_after == Decimal("5")
    assert ready_dispatch_context.balance.physical_quantity == Decimal("5")
    assert ready_dispatch_context.balance.reserved_quantity == Decimal("0")
    assert InventoryAuditEvent.objects.filter(
        movement=movement,
        event_type=InventoryAuditEvent.EventType.MOVEMENT_POSTED,
    ).exists()
