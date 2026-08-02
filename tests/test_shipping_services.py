from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.audit.models import FulfillmentAuditEvent, InventoryAuditEvent
from apps.fulfillment.models import FulfillmentOrder, Package, PickingLine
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
from apps.inventory.dispatch import post_reserved_dispatch
from apps.inventory.models import StockBalance, StockLedgerEntry, StockMovement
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
from apps.reservations.services import create_stock_reservation
from apps.shipping.models import (
    DeliveryEvidence,
    ReservationConsumption,
    Shipment,
    ShipmentLine,
    ShipmentPackage,
)
from apps.shipping.services import (
    add_delivery_evidence,
    confirm_shipment_delivery,
    create_shipment,
    dispatch_shipment,
    prepare_shipment_from_packages,
)
from apps.traceability.models import QualityStatus
from apps.warehouses.models import WarehouseUserAccess

pytestmark = pytest.mark.django_db


@dataclass
class ShippingContext:
    request: object
    reservation: StockReservation
    allocation: StockReservationAllocation
    fulfillment: FulfillmentOrder
    picking_line: PickingLine
    packages: list[Package]
    shipment: Shipment
    balance: StockBalance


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


def _grant_access(*, user, warehouse, actor, level):
    access = WarehouseUserAccess(
        user=user,
        warehouse=warehouse,
        access_level=level,
        created_by=actor,
        updated_by=actor,
    )
    access.full_clean()
    access._warehouse_access_service_write = True
    access.save(force_insert=True)
    return access


def _grant_permission(user, codename):
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label="shipping", codename=codename)
    )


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
    partial_dispatch_reason="",
    location=None,
    batch=None,
    serial_number=None,
) -> ShippingContext:
    requested_quantity = Decimal(requested)
    physical_quantity = Decimal(physical)
    warehouse.allows_commercial_reservations = True
    warehouse.save(update_fields=("allows_commercial_reservations",))
    balance = StockBalance.objects.create(
        product=product,
        warehouse=warehouse,
        location=location,
        batch=batch,
        serial_number=serial_number,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=physical_quantity,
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
        quantity=requested_quantity,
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
        verification_notes="Conteo conforme para despacho",
    )
    picking_line.refresh_from_db()
    fulfillment.refresh_from_db()

    quantities = [Decimal(item) for item in (package_quantities or [requested_quantity])]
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
            seal_number=f"SEAL-{index:03d}",
        ).package
        packages.append(package)

    if sum(quantities, Decimal("0")) == requested_quantity:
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
        partial_dispatch_reason=partial_dispatch_reason,
        driver_name="Operador de prueba",
        vehicle_plate="TST-001",
        invoice_reference="REF-FACTURA-TEXTO",
        dispatch_guide_reference="REF-GUIA-TEXTO",
    )
    selected = (
        packages
        if selected_package_indexes is None
        else [packages[index] for index in selected_package_indexes]
    )
    prepared = prepare_shipment_from_packages(
        shipment_id=shipment.pk,
        package_ids=[item.pk for item in selected],
        actor=actor,
        expected_version=shipment.version,
    )
    reservation.refresh_from_db()
    allocation = reservation.lines.get().allocations.get()
    balance.refresh_from_db()
    return ShippingContext(
        request=request,
        reservation=reservation,
        allocation=allocation,
        fulfillment=fulfillment,
        picking_line=picking_line,
        packages=packages,
        shipment=prepared.shipment,
        balance=balance,
    )


@pytest.fixture
def shipping_verifier(django_user_model):
    return django_user_model.objects.create_superuser(
        username="shipping-verifier",
        email="shipping-verifier@example.invalid",
        password="TestPass!2468",
    )


def test_create_and_prepare_are_stock_neutral_frozen_and_idempotent(
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
    )

    context.balance.refresh_from_db()
    context.reservation.refresh_from_db()
    prepared = context.shipment
    repeated = prepare_shipment_from_packages(
        shipment_id=prepared.pk,
        package_ids=[context.packages[0].pk],
        actor=inventory_actor,
        expected_version=1,
    )

    assert prepared.status == Shipment.Status.READY
    assert prepared.version == 2
    assert repeated.already_applied
    assert prepared.shipment_number == f"SHP-{prepared.pk:08d}"
    assert prepared.lines.count() == 1
    assert prepared.shipment_packages.count() == 1
    assert context.balance.physical_quantity == Decimal("100")
    assert context.balance.reserved_quantity == Decimal("5")
    assert context.reservation.status == StockReservation.Status.RESERVED
    assert not StockMovement.objects.exists()
    assert not StockLedgerEntry.objects.exists()
    assert not ReservationConsumption.objects.exists()

    prepared.driver_name = "Cambio fuera del servicio"
    with pytest.raises(ValidationError, match="inmutable"):
        prepared.save()


def test_dispatch_reduces_physical_and_reserved_and_creates_linked_ledgers(
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
        requested="20",
    )
    available_before = context.balance.available_quantity

    result = dispatch_shipment(
        shipment_id=context.shipment.pk,
        actor=inventory_actor,
        expected_version=context.shipment.version,
    )

    context.balance.refresh_from_db()
    context.reservation.refresh_from_db()
    context.allocation.refresh_from_db()
    context.fulfillment.refresh_from_db()
    context.packages[0].refresh_from_db()
    result.shipment.refresh_from_db()
    movement = StockMovement.objects.get(pk=result.movement_id)
    movement_line = movement.lines.get()
    stock_ledger = StockLedgerEntry.objects.get(movement=movement)
    consumption = ReservationConsumption.objects.select_related(
        "reservation_ledger_entry", "shipment_line"
    ).get()

    assert context.balance.physical_quantity == Decimal("80")
    assert context.balance.reserved_quantity == Decimal("0")
    assert context.balance.blocked_quantity == Decimal("0")
    assert context.balance.available_quantity == available_before == Decimal("80")
    assert movement.movement_type == StockMovement.MovementType.ISSUE
    assert movement.status == StockMovement.Status.POSTED
    assert movement.reference_number == result.shipment.shipment_number
    assert movement_line.quantity == Decimal("20")
    assert movement_line.source_warehouse == inventory_warehouse
    assert movement_line.source_location == inventory_location
    assert stock_ledger.quantity_delta == Decimal("-20")
    assert stock_ledger.balance_after == Decimal("80")
    assert consumption.quantity == Decimal("20")
    assert consumption.allocation == context.allocation
    assert consumption.shipment_line.stock_movement_line == movement_line
    assert consumption.reservation_ledger_entry.event_type == (
        ReservationLedgerEntry.EventType.CONSUMED
    )
    assert consumption.reservation_ledger_entry.quantity_delta == Decimal("-20")
    assert consumption.reservation_ledger_entry.reserved_balance_after == Decimal("0")
    assert context.allocation.status == StockReservationAllocation.Status.CONSUMED
    assert context.reservation.status == StockReservation.Status.CONSUMED
    assert context.fulfillment.status == FulfillmentOrder.Status.DISPATCHED
    assert context.packages[0].status == Package.Status.DISPATCHED
    assert result.shipment.status == Shipment.Status.DISPATCHED
    assert InventoryAuditEvent.objects.filter(movement=movement).exists()
    assert FulfillmentAuditEvent.objects.filter(shipment=result.shipment).exists()


def test_stale_dispatch_is_rejected_without_mutation_and_audited_after_rollback(
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
    )

    with pytest.raises(ValidationError, match="versión"):
        dispatch_shipment(
            shipment_id=context.shipment.pk,
            actor=inventory_actor,
            expected_version=context.shipment.version + 1,
        )

    context.balance.refresh_from_db()
    assert context.balance.physical_quantity == Decimal("100")
    assert context.balance.reserved_quantity == Decimal("5")
    assert not ReservationConsumption.objects.exists()
    assert FulfillmentAuditEvent.objects.filter(
        shipment=context.shipment,
        event_type=FulfillmentAuditEvent.EventType.SHIPMENT_DISPATCH_REJECTED,
    ).exists()
    assert FulfillmentAuditEvent.objects.filter(
        shipment=context.shipment,
        event_type=FulfillmentAuditEvent.EventType.STALE_VERSION_REJECTED,
    ).exists()


def test_second_dispatch_is_idempotent_without_duplicate_history(
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
    )
    first = dispatch_shipment(
        shipment_id=context.shipment.pk,
        actor=inventory_actor,
        expected_version=context.shipment.version,
    )
    counts = (
        StockMovement.objects.count(),
        StockLedgerEntry.objects.count(),
        ReservationLedgerEntry.objects.filter(
            event_type=ReservationLedgerEntry.EventType.CONSUMED
        ).count(),
        ReservationConsumption.objects.count(),
    )

    repeated = dispatch_shipment(
        shipment_id=context.shipment.pk,
        actor=inventory_actor,
        expected_version=context.shipment.version,
    )

    context.balance.refresh_from_db()
    assert repeated.already_dispatched
    assert repeated.movement_id == first.movement_id
    assert (
        StockMovement.objects.count(),
        StockLedgerEntry.objects.count(),
        ReservationLedgerEntry.objects.filter(
            event_type=ReservationLedgerEntry.EventType.CONSUMED
        ).count(),
        ReservationConsumption.objects.count(),
    ) == counts
    assert context.balance.physical_quantity == Decimal("95")
    assert context.balance.reserved_quantity == Decimal("0")


def test_partial_dispatch_preserves_active_remainder_and_available_quantity(
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        requested="10",
        package_quantities=["4"],
        allow_partial_dispatch=True,
        partial_dispatch_reason="Primera entrega operativa autorizada",
    )
    available_before = context.balance.available_quantity

    dispatch_shipment(
        shipment_id=context.shipment.pk,
        actor=inventory_actor,
        expected_version=context.shipment.version,
    )

    context.balance.refresh_from_db()
    context.allocation.refresh_from_db()
    context.reservation.refresh_from_db()
    context.fulfillment.refresh_from_db()
    assert context.balance.physical_quantity == Decimal("96")
    assert context.balance.reserved_quantity == Decimal("6")
    assert context.balance.available_quantity == available_before == Decimal("90")
    assert context.allocation.status == StockReservationAllocation.Status.PARTIALLY_CONSUMED
    assert context.allocation.consumed_quantity == Decimal("4")
    assert context.allocation.active_quantity == Decimal("6")
    assert context.reservation.status == StockReservation.Status.PARTIALLY_CONSUMED
    assert context.fulfillment.status == FulfillmentOrder.Status.PARTIALLY_DISPATCHED


def test_two_partial_shipments_finish_the_same_reservation_without_double_consumption(
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        requested="10",
        package_quantities=["4", "6"],
        selected_package_indexes=[0],
        allow_partial_dispatch=True,
        partial_dispatch_reason="Despacho inicial de cuatro unidades",
    )
    dispatch_shipment(
        shipment_id=context.shipment.pk,
        actor=inventory_actor,
        expected_version=context.shipment.version,
    )
    context.fulfillment.refresh_from_db()
    second = create_shipment(
        fulfillment_order_id=context.fulfillment.pk,
        actor=inventory_actor,
        origin_warehouse=inventory_warehouse,
        shipment_type=Shipment.ShipmentType.COMPANY_VEHICLE,
    )
    second = prepare_shipment_from_packages(
        shipment_id=second.pk,
        package_ids=[context.packages[1].pk],
        actor=inventory_actor,
        expected_version=second.version,
    ).shipment

    dispatch_shipment(
        shipment_id=second.pk,
        actor=inventory_actor,
        expected_version=second.version,
    )

    context.balance.refresh_from_db()
    context.allocation.refresh_from_db()
    context.reservation.refresh_from_db()
    context.fulfillment.refresh_from_db()
    assert context.balance.physical_quantity == Decimal("90")
    assert context.balance.reserved_quantity == Decimal("0")
    assert context.allocation.status == StockReservationAllocation.Status.CONSUMED
    assert context.allocation.consumed_quantity == Decimal("10")
    assert context.reservation.status == StockReservation.Status.CONSUMED
    assert context.fulfillment.status == FulfillmentOrder.Status.DISPATCHED


def test_one_shipment_aggregates_physical_line_and_keeps_consumption_per_package_item(
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        requested="10",
        package_quantities=["4", "6"],
    )

    result = dispatch_shipment(
        shipment_id=context.shipment.pk,
        actor=inventory_actor,
        expected_version=context.shipment.version,
    )

    shipment_lines = list(
        result.shipment.lines.select_related("stock_movement_line").order_by("pk")
    )
    movement_line_ids = {line.stock_movement_line_id for line in shipment_lines}
    assert [line.quantity for line in shipment_lines] == [Decimal("4"), Decimal("6")]
    assert len(movement_line_ids) == 1
    movement_line = shipment_lines[0].stock_movement_line
    assert movement_line.quantity == Decimal("10")
    assert StockLedgerEntry.objects.filter(movement_id=result.movement_id).count() == 1
    assert (
        ReservationConsumption.objects.filter(shipment_line__shipment=result.shipment).count() == 2
    )
    assert ReservationConsumption.objects.count() == 2
    assert sum(
        ReservationConsumption.objects.values_list("quantity", flat=True), Decimal("0")
    ) == Decimal("10")


def test_partial_dispatch_requires_explicit_authorization_and_permission(
    django_user_model,
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    second_inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        requested="10",
        package_quantities=["4"],
    )
    baseline = (context.balance.physical_quantity, context.balance.reserved_quantity)

    with pytest.raises(ValidationError, match="parcial"):
        dispatch_shipment(
            shipment_id=context.shipment.pk,
            actor=inventory_actor,
            expected_version=context.shipment.version,
        )
    context.balance.refresh_from_db()
    assert (context.balance.physical_quantity, context.balance.reserved_quantity) == baseline
    assert not ReservationConsumption.objects.exists()
    assert not StockMovement.objects.exists()

    # Rebuild with partial authorization so the missing permission is isolated.
    authorized = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=second_inventory_warehouse,
        requested="3",
        physical="10",
        package_quantities=["1"],
        allow_partial_dispatch=True,
        partial_dispatch_reason="Autorización registrada",
    )
    limited = django_user_model.objects.create_user(
        username="dispatch-without-partial",
        email="dispatch-without-partial@example.invalid",
        password="TestPass!2468",
    )
    _grant_permission(limited, "dispatch_shipment")
    _grant_access(
        user=limited,
        warehouse=second_inventory_warehouse,
        actor=inventory_actor,
        level=WarehouseUserAccess.AccessLevel.MANAGE,
    )
    with pytest.raises(PermissionDenied, match="permiso"):
        dispatch_shipment(
            shipment_id=authorized.shipment.pk,
            actor=limited,
            expected_version=authorized.shipment.version,
        )
    authorized.balance.refresh_from_db()
    assert authorized.balance.physical_quantity == Decimal("10")
    assert authorized.balance.reserved_quantity == Decimal("3")


def test_dispatch_requires_manage_access_even_with_business_permission(
    django_user_model,
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
    )
    operator = django_user_model.objects.create_user(
        username="shipping-operate-only",
        email="shipping-operate-only@example.invalid",
        password="TestPass!2468",
    )
    _grant_permission(operator, "dispatch_shipment")
    _grant_access(
        user=operator,
        warehouse=inventory_warehouse,
        actor=inventory_actor,
        level=WarehouseUserAccess.AccessLevel.OPERATE,
    )

    with pytest.raises(PermissionDenied):
        dispatch_shipment(
            shipment_id=context.shipment.pk,
            actor=operator,
            expected_version=context.shipment.version,
        )
    context.balance.refresh_from_db()
    assert context.balance.physical_quantity == Decimal("100")
    assert context.balance.reserved_quantity == Decimal("5")
    assert not ReservationConsumption.objects.exists()


def test_inactive_actor_is_rejected_before_dispatch_mutations(
    django_user_model,
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
    )
    inactive = django_user_model.objects.create_user(
        username="inactive-dispatcher",
        email="inactive-dispatcher@example.invalid",
        password="TestPass!2468",
        is_active=False,
    )
    _grant_permission(inactive, "dispatch_shipment")

    with pytest.raises(PermissionDenied, match="activo"):
        dispatch_shipment(
            shipment_id=context.shipment.pk,
            actor=inactive,
            expected_version=context.shipment.version,
        )
    assert not StockMovement.objects.exists()


def test_dispatch_rolls_back_physical_ledger_if_consumption_insert_fails(
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
    )
    consumed_ledgers_before = ReservationLedgerEntry.objects.filter(
        event_type=ReservationLedgerEntry.EventType.CONSUMED
    ).count()

    with (
        patch.object(ReservationConsumption, "save", side_effect=RuntimeError("forced failure")),
        pytest.raises(RuntimeError, match="forced failure"),
    ):
        dispatch_shipment(
            shipment_id=context.shipment.pk,
            actor=inventory_actor,
            expected_version=context.shipment.version,
        )

    context.balance.refresh_from_db()
    context.shipment.refresh_from_db()
    context.packages[0].refresh_from_db()
    assert context.balance.physical_quantity == Decimal("100")
    assert context.balance.reserved_quantity == Decimal("5")
    assert context.shipment.status == Shipment.Status.READY
    assert context.packages[0].status == Package.Status.SEALED
    assert not StockMovement.objects.exists()
    assert not StockLedgerEntry.objects.exists()
    assert not ReservationConsumption.objects.exists()
    assert (
        ReservationLedgerEntry.objects.filter(
            event_type=ReservationLedgerEntry.EventType.CONSUMED
        ).count()
        == consumed_ledgers_before
    )


def test_dispatch_revalidates_verified_quantity_and_terminal_allocation(
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
    )
    PickingLine.objects.filter(pk=context.picking_line.pk).service_update(
        picked_quantity=Decimal("4"), verified_quantity=Decimal("4")
    )
    with pytest.raises(ValidationError, match="verificado"):
        dispatch_shipment(
            shipment_id=context.shipment.pk,
            actor=inventory_actor,
            expected_version=context.shipment.version,
        )
    assert not StockMovement.objects.exists()

    PickingLine.objects.filter(pk=context.picking_line.pk).service_update(
        picked_quantity=Decimal("5"), verified_quantity=Decimal("5")
    )
    StockReservationAllocation.objects.filter(pk=context.allocation.pk).service_update(
        status=StockReservationAllocation.Status.RELEASED
    )
    with pytest.raises(ValidationError, match="reservada activa"):
        dispatch_shipment(
            shipment_id=context.shipment.pk,
            actor=inventory_actor,
            expected_version=context.shipment.version,
        )
    context.balance.refresh_from_db()
    assert context.balance.physical_quantity == Decimal("100")
    assert context.balance.reserved_quantity == Decimal("5")


def test_valid_batch_and_location_are_preserved_and_expired_batch_is_rejected(
    inventory_actor,
    shipping_verifier,
    batch_product,
    active_batch,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=batch_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
        batch=active_batch,
    )
    active_batch.expiry_date = timezone.localdate() - timedelta(days=1)
    active_batch.save(update_fields=("expiry_date",))

    with pytest.raises(ValidationError, match="vencido"):
        dispatch_shipment(
            shipment_id=context.shipment.pk,
            actor=inventory_actor,
            expected_version=context.shipment.version,
        )
    context.balance.refresh_from_db()
    assert context.balance.physical_quantity == Decimal("100")
    assert context.balance.reserved_quantity == Decimal("5")
    assert not ReservationConsumption.objects.exists()


def test_serial_dispatch_consumes_exactly_once_and_preserves_identity(
    inventory_actor,
    shipping_verifier,
    serial_product,
    active_serial,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=serial_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
        serial_number=active_serial,
        requested="1",
        physical="1",
    )
    first = dispatch_shipment(
        shipment_id=context.shipment.pk,
        actor=inventory_actor,
        expected_version=context.shipment.version,
    )
    repeated = dispatch_shipment(
        shipment_id=context.shipment.pk,
        actor=inventory_actor,
        expected_version=context.shipment.version,
    )

    context.balance.refresh_from_db()
    movement_line = StockMovement.objects.get(pk=first.movement_id).lines.get()
    consumption = ReservationConsumption.objects.get()
    assert repeated.already_dispatched
    assert context.balance.physical_quantity == Decimal("0")
    assert context.balance.reserved_quantity == Decimal("0")
    assert movement_line.serial_number == active_serial
    assert movement_line.quantity == Decimal("1")
    assert consumption.quantity == Decimal("1")
    assert ReservationConsumption.objects.count() == 1


def test_delivery_is_idempotent_and_does_not_mutate_stock_or_reservation(
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
    )
    dispatched = dispatch_shipment(
        shipment_id=context.shipment.pk,
        actor=inventory_actor,
        expected_version=context.shipment.version,
    ).shipment
    context.balance.refresh_from_db()
    context.reservation.refresh_from_db()
    baseline = (
        context.balance.physical_quantity,
        context.balance.reserved_quantity,
        context.reservation.status,
        ReservationConsumption.objects.count(),
    )

    delivered = confirm_shipment_delivery(
        shipment_id=dispatched.pk,
        actor=inventory_actor,
        expected_version=dispatched.version,
        received_by_name="María Receptora",
        delivery_notes="Entrega conforme",
    ).shipment
    repeated = confirm_shipment_delivery(
        shipment_id=dispatched.pk,
        actor=inventory_actor,
        expected_version=dispatched.version,
        received_by_name="Valor ignorado por idempotencia",
    )

    context.balance.refresh_from_db()
    context.reservation.refresh_from_db()
    context.fulfillment.refresh_from_db()
    delivered.refresh_from_db()
    assert repeated.already_applied
    assert delivered.status == Shipment.Status.DELIVERED
    assert delivered.received_by_name == "María Receptora"
    assert delivered.delivered_by == inventory_actor
    assert delivered.delivered_at is not None
    assert context.fulfillment.status == FulfillmentOrder.Status.DELIVERED
    assert (
        context.balance.physical_quantity,
        context.balance.reserved_quantity,
        context.reservation.status,
        ReservationConsumption.objects.count(),
    ) == baseline


def test_delivery_of_partial_dispatch_keeps_fulfillment_partially_delivered(
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        requested="10",
        package_quantities=["4"],
        allow_partial_dispatch=True,
        partial_dispatch_reason="Entrega parcial autorizada",
    )
    dispatched = dispatch_shipment(
        shipment_id=context.shipment.pk,
        actor=inventory_actor,
        expected_version=context.shipment.version,
    ).shipment

    confirm_shipment_delivery(
        shipment_id=dispatched.pk,
        actor=inventory_actor,
        expected_version=dispatched.version,
        received_by_name="Receptor parcial",
    )

    context.fulfillment.refresh_from_db()
    context.reservation.refresh_from_db()
    context.balance.refresh_from_db()
    assert context.fulfillment.status == FulfillmentOrder.Status.PARTIALLY_DELIVERED
    assert context.reservation.status == StockReservation.Status.PARTIALLY_CONSUMED
    assert context.balance.physical_quantity == Decimal("96")
    assert context.balance.reserved_quantity == Decimal("6")


def test_delivery_evidence_service_enforces_status_access_and_immutability(
    django_user_model,
    settings,
    tmp_path,
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    settings.MEDIA_ROOT = tmp_path
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
    )
    valid_pdf = SimpleUploadedFile(
        "proof.pdf",
        b"%PDF-1.7\nshipping evidence",
        content_type="application/pdf",
    )

    with pytest.raises(ValidationError, match="despacho confirmado"):
        add_delivery_evidence(
            shipment_id=context.shipment.pk,
            actor=inventory_actor,
            evidence_type=DeliveryEvidence.EvidenceType.RECEIPT,
            file=valid_pdf,
        )

    dispatched = dispatch_shipment(
        shipment_id=context.shipment.pk,
        actor=inventory_actor,
        expected_version=context.shipment.version,
    ).shipment
    with pytest.raises(ValidationError, match="archivo o registrar una referencia"):
        add_delivery_evidence(
            shipment_id=dispatched.pk,
            actor=inventory_actor,
            evidence_type=DeliveryEvidence.EvidenceType.OTHER,
        )

    no_access = django_user_model.objects.create_user(
        username="evidence-without-access",
        email="evidence-without-access@example.invalid",
        password="TestPass!2468",
    )
    _grant_permission(no_access, "upload_delivery_evidence")
    with pytest.raises(PermissionDenied):
        add_delivery_evidence(
            shipment_id=dispatched.pk,
            actor=no_access,
            evidence_type=DeliveryEvidence.EvidenceType.OTHER,
            reference_text="REF-DENIED",
        )

    stored = add_delivery_evidence(
        shipment_id=dispatched.pk,
        actor=inventory_actor,
        evidence_type=DeliveryEvidence.EvidenceType.RECEIPT,
        file=SimpleUploadedFile(
            "proof.pdf",
            b"%PDF-1.7\nshipping evidence",
            content_type="application/pdf",
        ),
        reference_text="POD-001",
        notes="Recepción conforme",
    )
    reference_only = add_delivery_evidence(
        shipment_id=dispatched.pk,
        actor=inventory_actor,
        evidence_type=DeliveryEvidence.EvidenceType.OTHER,
        reference_text="POD-EXTERNAL-002",
    )

    assert stored.file.name.startswith(f"delivery_evidence/{dispatched.pk}/")
    assert stored.file.name.endswith(".pdf")
    assert stored.uploaded_by == inventory_actor
    assert not reference_only.file
    assert DeliveryEvidence.objects.count() == 2
    stored.notes = "Intento de edición"
    with pytest.raises(ValidationError, match="inmutable"):
        stored.save()
    with pytest.raises(ValidationError, match="no puede eliminarse"):
        stored.delete()
    with pytest.raises(ValidationError, match="servicio"):
        DeliveryEvidence.objects.filter(pk=stored.pk).update(notes="Cambio directo")
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        DeliveryEvidence.objects.filter(pk=stored.pk).delete()


@pytest.mark.django_db(transaction=True)
def test_shipping_history_and_internal_dispatch_api_are_protected(
    inventory_actor,
    shipping_verifier,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    context = _build_ready_shipment(
        actor=inventory_actor,
        verifier=shipping_verifier,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
    )
    dispatch_shipment(
        shipment_id=context.shipment.pk,
        actor=inventory_actor,
        expected_version=context.shipment.version,
    )
    line = ShipmentLine.objects.get()
    consumption = ReservationConsumption.objects.get()
    stock_ledger = StockLedgerEntry.objects.get()
    reservation_ledger = ReservationLedgerEntry.objects.get(
        event_type=ReservationLedgerEntry.EventType.CONSUMED
    )

    with pytest.raises(ValidationError, match="despacho"):
        line.quantity = Decimal("1")
        line.save()
    with pytest.raises(ValidationError, match="inmutables"):
        consumption.quantity = Decimal("1")
        consumption.save()
    with pytest.raises(ValidationError, match="inmutables"):
        consumption.delete()
    with pytest.raises(ValidationError, match="inmutable"):
        StockLedgerEntry.objects.filter(pk=stock_ledger.pk).update(quantity_delta=Decimal("0"))
    with pytest.raises(ValidationError, match="inmutable"):
        ReservationLedgerEntry.objects.filter(pk=reservation_ledger.pk).update(
            quantity_delta=Decimal("0")
        )
    with pytest.raises(ValidationError, match="eliminar"):
        ShipmentPackage.objects.filter(shipment=context.shipment).delete()
    with pytest.raises(RuntimeError, match="activa"):
        post_reserved_dispatch(
            shipment=None,
            shipment_lines=[],
            balances_by_id={},
            allocations_by_id={},
            actor=inventory_actor,
        )
