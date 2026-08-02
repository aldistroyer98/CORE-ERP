from decimal import Decimal
from io import StringIO

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from apps.audit.models import FulfillmentAuditEvent
from apps.fulfillment.models import FulfillmentOrder, Package, PickingLine, PickingList
from apps.fulfillment.services import (
    add_picking_line_to_package,
    assign_picking_list,
    cancel_fulfillment_before_dispatch,
    close_fulfillment_order,
    complete_packing,
    complete_picking,
    create_package,
    create_picking_wave_for_unassigned_allocations,
    record_picked_quantity,
    release_request_to_warehouse,
    remove_package_item,
    reopen_package,
    reopen_picking_after_discrepancy,
    report_picking_discrepancy,
    seal_package,
    start_picking,
    verify_picking,
)
from apps.inventory.models import StockBalance, StockLedgerEntry, StockMovement
from apps.orders.services import (
    approve_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
)
from apps.reservations.models import ReservationLedgerEntry, StockReservation
from apps.reservations.services import create_stock_reservation, top_up_stock_reservation
from apps.shipping.models import Shipment
from apps.shipping.services import (
    confirm_shipment_delivery,
    create_shipment,
    dispatch_shipment,
    prepare_shipment_from_packages,
)
from apps.traceability.models import QualityStatus
from apps.warehouses.models import WarehouseLocation, WarehouseUserAccess
from apps.warehouses.services import set_warehouse_user_access_active

pytestmark = pytest.mark.django_db


def _approve(request, actor):
    submit_commercial_request(
        request_id=request.pk,
        actor=actor,
        expected_version=request.version,
    )
    start_commercial_request_review(request_id=request.pk, actor=actor, expected_version=2)
    return approve_commercial_request(
        request_id=request.pk,
        actor=actor,
        expected_version=3,
    ).request


def _stock(product, warehouse, quantity, *, location=None, batch=None, serial=None):
    warehouse.allows_commercial_reservations = True
    warehouse.save(update_fields=("allows_commercial_reservations",))
    return StockBalance.objects.create(
        product=product,
        warehouse=warehouse,
        location=location,
        batch=batch,
        serial_number=serial,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal(quantity),
    )


def _reserved_request(*, order_request_factory, actor, product, warehouse, quantity="5", stock="5"):
    balance = _stock(product, warehouse, stock)
    request = _approve(
        order_request_factory(
            actor=actor,
            advisor=actor,
            product=product,
            quantity=Decimal(quantity),
        ),
        actor,
    )
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=actor,
        expected_request_version=request.version,
    ).reservation
    balance.refresh_from_db()
    return request, reservation, balance


def _ready_shipment(
    *,
    django_user_model,
    order_request_factory,
    actor,
    product,
    warehouse,
    quantity="2",
):
    request, reservation, balance = _reserved_request(
        order_request_factory=order_request_factory,
        actor=actor,
        product=product,
        warehouse=warehouse,
        quantity=quantity,
        stock="5",
    )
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
    line = picking.lines.get()
    picking = record_picked_quantity(
        picking_line_id=line.pk,
        quantity=Decimal(quantity),
        actor=actor,
        expected_version=picking.version,
    ).picking_list
    picking = complete_picking(
        picking_list_id=picking.pk,
        actor=actor,
        expected_version=picking.version,
    ).picking_list
    verifier = django_user_model.objects.create_superuser(
        username=f"fulfillment-lock-verifier-{request.pk}",
        email=f"fulfillment-lock-verifier-{request.pk}@example.invalid",
        password="TestPass!2468",
    )
    verify_picking(
        picking_list_id=picking.pk,
        actor=verifier,
        expected_version=picking.version,
    )
    fulfillment.refresh_from_db()
    line.refresh_from_db()
    package = create_package(
        fulfillment_order_id=fulfillment.pk,
        origin_warehouse_id=warehouse.pk,
        package_type=Package.PackageType.BOX,
        actor=actor,
        expected_version=fulfillment.version,
    ).package
    package = add_picking_line_to_package(
        package_id=package.pk,
        picking_line_id=line.pk,
        quantity=Decimal(quantity),
        actor=actor,
        expected_version=package.version,
    ).package
    package = seal_package(
        package_id=package.pk,
        actor=actor,
        expected_version=package.version,
        seal_number=f"LOCK-{request.pk}",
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
    )
    shipment = prepare_shipment_from_packages(
        shipment_id=shipment.pk,
        package_ids=[package.pk],
        actor=actor,
        expected_version=shipment.version,
    ).shipment
    return fulfillment, reservation, balance, package, shipment


def test_release_is_idempotent_and_creates_one_picking_list_per_warehouse(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    second_inventory_warehouse,
    order_request_factory,
):
    first = _stock(inventory_product, inventory_warehouse, "2")
    second = _stock(inventory_product, second_inventory_warehouse, "3")
    request = _approve(
        order_request_factory(
            actor=inventory_actor,
            advisor=inventory_actor,
            quantity=Decimal("5"),
        ),
        inventory_actor,
    )
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=inventory_actor,
        expected_request_version=request.version,
        allow_cross_warehouse=True,
    ).reservation
    physical_before = (first.physical_quantity, second.physical_quantity)
    reservation_ledger_before = ReservationLedgerEntry.objects.count()

    result = release_request_to_warehouse(
        commercial_request_id=request.pk,
        actor=inventory_actor,
        expected_request_version=request.version,
    )
    repeated = release_request_to_warehouse(
        commercial_request_id=request.pk,
        actor=inventory_actor,
        expected_request_version=request.version,
    )

    assert repeated.already_applied
    assert repeated.fulfillment_order == result.fulfillment_order
    assert result.fulfillment_order.reservation == reservation
    assert result.fulfillment_order.picking_lists.count() == 2
    assert result.fulfillment_order.picking_lists.values("warehouse_id").distinct().count() == 2
    assert PickingLine.objects.count() == 2
    first.refresh_from_db()
    second.refresh_from_db()
    assert (first.physical_quantity, second.physical_quantity) == physical_before
    assert (first.reserved_quantity, second.reserved_quantity) == (
        Decimal("2"),
        Decimal("3"),
    )
    assert ReservationLedgerEntry.objects.count() == reservation_ledger_before
    assert not StockMovement.objects.exists()
    assert not StockLedgerEntry.objects.exists()


def test_release_rejection_audit_survives_the_business_rollback(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    request, _reservation, balance = _reserved_request(
        order_request_factory=order_request_factory,
        actor=inventory_actor,
        product=inventory_product,
        warehouse=inventory_warehouse,
        quantity="3",
        stock="5",
    )

    with pytest.raises(ValidationError, match="versión actual"):
        release_request_to_warehouse(
            commercial_request_id=request.pk,
            actor=inventory_actor,
            expected_request_version=request.version + 1,
        )

    assert not FulfillmentOrder.objects.exists()
    balance.refresh_from_db()
    assert balance.physical_quantity == Decimal("5")
    assert balance.reserved_quantity == Decimal("3")
    events = FulfillmentAuditEvent.objects.filter(
        metadata__commercial_request_id=request.pk
    ).values_list("event_type", flat=True)
    assert set(events) == {
        FulfillmentAuditEvent.EventType.FULFILLMENT_RELEASE_REJECTED,
        FulfillmentAuditEvent.EventType.STALE_VERSION_REJECTED,
    }


def test_top_up_after_release_creates_a_second_wave_and_is_idempotent(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    _stock(inventory_product, inventory_warehouse, "2")
    request = _approve(
        order_request_factory(
            actor=inventory_actor,
            advisor=inventory_actor,
            quantity=Decimal("5"),
        ),
        inventory_actor,
    )
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=inventory_actor,
        expected_request_version=request.version,
        allow_partial=True,
    ).reservation
    fulfillment = release_request_to_warehouse(
        commercial_request_id=request.pk,
        actor=inventory_actor,
        expected_request_version=request.version,
        allow_partial_reservation=True,
        partial_reason="Atención inicial parcial",
    ).fulfillment_order
    assert fulfillment.picking_lists.get().wave_number == 1

    location = WarehouseLocation.objects.create(
        warehouse=inventory_warehouse,
        code="TOP-UP",
        name="Ubicación de top-up",
    )
    _stock(inventory_product, inventory_warehouse, "3", location=location)
    top_up_stock_reservation(
        reservation_id=reservation.pk,
        actor=inventory_actor,
        expected_version=reservation.version,
    )
    wave = create_picking_wave_for_unassigned_allocations(
        fulfillment_order=fulfillment,
        actor=inventory_actor,
    )
    repeated = create_picking_wave_for_unassigned_allocations(
        fulfillment_order=fulfillment,
        actor=inventory_actor,
    )

    assert wave.created_line_count == 1
    assert [item.wave_number for item in wave.picking_lists] == [2]
    assert repeated.already_applied
    assert fulfillment.picking_lists.count() == 2


def test_picking_verification_and_packing_do_not_mutate_stock_or_reservation(
    client,
    django_user_model,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    request, reservation, balance = _reserved_request(
        order_request_factory=order_request_factory,
        actor=inventory_actor,
        product=inventory_product,
        warehouse=inventory_warehouse,
    )
    fulfillment = release_request_to_warehouse(
        commercial_request_id=request.pk,
        actor=inventory_actor,
        expected_request_version=request.version,
    ).fulfillment_order
    picking = fulfillment.picking_lists.get()
    verifier = django_user_model.objects.create_superuser(
        username="fulfillment-verifier",
        email="fulfillment-verifier@example.invalid",
        password="TestPass!2468",
    )
    baseline = (
        balance.physical_quantity,
        balance.reserved_quantity,
        ReservationLedgerEntry.objects.count(),
    )

    picking = assign_picking_list(
        picking_list_id=picking.pk,
        assigned_to=inventory_actor,
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    picking = start_picking(
        picking_list_id=picking.pk,
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    line = picking.lines.get()
    picking = record_picked_quantity(
        picking_line_id=line.pk,
        quantity=Decimal("5"),
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    picking = complete_picking(
        picking_list_id=picking.pk,
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    with pytest.raises(PermissionDenied, match="distinto"):
        verify_picking(
            picking_list_id=picking.pk,
            actor=inventory_actor,
            expected_version=picking.version,
        )
    picking = verify_picking(
        picking_list_id=picking.pk,
        actor=verifier,
        expected_version=picking.version,
        verification_notes="Conteo conforme",
    ).picking_list
    fulfillment.refresh_from_db()
    package = create_package(
        fulfillment_order_id=fulfillment.pk,
        origin_warehouse_id=inventory_warehouse.pk,
        package_type=Package.PackageType.BOX,
        actor=inventory_actor,
        expected_version=fulfillment.version,
    ).package
    with pytest.raises(ValidationError, match="supera"):
        add_picking_line_to_package(
            package_id=package.pk,
            picking_line_id=line.pk,
            quantity=Decimal("6"),
            actor=inventory_actor,
            expected_version=package.version,
        )
    package = add_picking_line_to_package(
        package_id=package.pk,
        picking_line_id=line.pk,
        quantity=Decimal("2"),
        actor=inventory_actor,
        expected_version=package.version,
    ).package
    first_item = package.items.get()
    package = remove_package_item(
        package_item_id=first_item.pk,
        actor=inventory_actor,
        expected_version=package.version,
    ).package
    package = add_picking_line_to_package(
        package_id=package.pk,
        picking_line_id=line.pk,
        quantity=Decimal("2"),
        actor=inventory_actor,
        expected_version=package.version,
    ).package
    package = seal_package(
        package_id=package.pk,
        actor=inventory_actor,
        expected_version=package.version,
        seal_number="SEAL-001",
    ).package
    package = reopen_package(
        package_id=package.pk,
        actor=inventory_actor,
        expected_version=package.version,
        reason="Reconteo de control antes del despacho",
    ).package
    package = seal_package(
        package_id=package.pk,
        actor=inventory_actor,
        expected_version=package.version,
        seal_number="SEAL-001-R",
    ).package
    fulfillment.refresh_from_db()
    second_package = create_package(
        fulfillment_order_id=fulfillment.pk,
        origin_warehouse_id=inventory_warehouse.pk,
        package_type=Package.PackageType.BOX,
        actor=inventory_actor,
        expected_version=fulfillment.version,
    ).package
    second_package = add_picking_line_to_package(
        package_id=second_package.pk,
        picking_line_id=line.pk,
        quantity=Decimal("3"),
        actor=inventory_actor,
        expected_version=second_package.version,
    ).package
    second_package = seal_package(
        package_id=second_package.pk,
        actor=inventory_actor,
        expected_version=second_package.version,
        seal_number="SEAL-002",
    ).package
    fulfillment.refresh_from_db()
    packed = complete_packing(
        fulfillment_order_id=fulfillment.pk,
        actor=inventory_actor,
        expected_version=fulfillment.version,
    ).fulfillment_order
    package = reopen_package(
        package_id=package.pk,
        actor=inventory_actor,
        expected_version=package.version,
        reason="Reapertura posterior al cierre de packing",
    ).package
    fulfillment.refresh_from_db()
    assert fulfillment.status == FulfillmentOrder.Status.PACKING
    assert fulfillment.completed_at is None
    package = seal_package(
        package_id=package.pk,
        actor=inventory_actor,
        expected_version=package.version,
        seal_number="SEAL-001-FINAL",
    ).package
    fulfillment.refresh_from_db()
    packed = complete_packing(
        fulfillment_order_id=fulfillment.pk,
        actor=inventory_actor,
        expected_version=fulfillment.version,
    ).fulfillment_order

    assert picking.status == PickingList.Status.VERIFIED
    assert package.status == Package.Status.SEALED
    assert second_package.status == Package.Status.SEALED
    assert fulfillment.packages.count() == 2
    assert packed.status == FulfillmentOrder.Status.PACKED
    balance.refresh_from_db()
    reservation.refresh_from_db()
    assert (
        balance.physical_quantity,
        balance.reserved_quantity,
        ReservationLedgerEntry.objects.count(),
    ) == baseline
    assert reservation.status == StockReservation.Status.RESERVED
    assert not StockMovement.objects.exists()
    client.force_login(inventory_actor)
    assert client.get(reverse("fulfillment:package-detail", args=(package.pk,))).status_code == 200


@pytest.mark.parametrize(
    ("product_fixture", "identity_fixture", "identity_field"),
    (
        ("batch_product", "active_batch", "batch"),
        ("serial_product", "active_serial", "serial"),
    ),
)
def test_batch_and_serial_dimensions_survive_picking_verification_and_packing(
    request: pytest.FixtureRequest,
    django_user_model,
    inventory_actor,
    inventory_warehouse,
    order_request_factory,
    product_fixture,
    identity_fixture,
    identity_field,
):
    product = request.getfixturevalue(product_fixture)
    identity = request.getfixturevalue(identity_fixture)
    stock_kwargs = {identity_field: identity}
    model_field = "batch" if identity_field == "batch" else "serial_number"
    balance = _stock(
        product,
        inventory_warehouse,
        "1",
        **stock_kwargs,
    )
    commercial_request = _approve(
        order_request_factory(
            actor=inventory_actor,
            advisor=inventory_actor,
            product=product,
            quantity=Decimal("1"),
        ),
        inventory_actor,
    )
    create_stock_reservation(
        commercial_request_id=commercial_request.pk,
        actor=inventory_actor,
        expected_request_version=commercial_request.version,
    )
    fulfillment = release_request_to_warehouse(
        commercial_request_id=commercial_request.pk,
        actor=inventory_actor,
        expected_request_version=commercial_request.version,
    ).fulfillment_order
    picking = fulfillment.picking_lists.get()
    line = picking.lines.get()
    assert getattr(line, f"{model_field}_id") == identity.pk
    picking = start_picking(
        picking_list_id=picking.pk,
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    picking = record_picked_quantity(
        picking_line_id=line.pk,
        quantity=Decimal("1"),
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    picking = complete_picking(
        picking_list_id=picking.pk,
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    verifier = django_user_model.objects.create_superuser(
        username=f"tracked-verifier-{identity_field}",
        email=f"tracked-verifier-{identity_field}@example.invalid",
        password="TestPass!2468",
    )
    verify_picking(
        picking_list_id=picking.pk,
        actor=verifier,
        expected_version=picking.version,
    )
    fulfillment.refresh_from_db()
    package = create_package(
        fulfillment_order_id=fulfillment.pk,
        origin_warehouse_id=inventory_warehouse.pk,
        package_type=Package.PackageType.BOX,
        actor=inventory_actor,
        expected_version=fulfillment.version,
    ).package
    package = add_picking_line_to_package(
        package_id=package.pk,
        picking_line_id=line.pk,
        quantity=Decimal("1"),
        actor=inventory_actor,
        expected_version=package.version,
    ).package
    item = package.items.get()

    assert getattr(item, f"{model_field}_id") == identity.pk
    balance.refresh_from_db()
    assert balance.physical_quantity == Decimal("1")
    assert balance.reserved_quantity == Decimal("1")
    assert not StockMovement.objects.exists()


def test_discrepancy_can_be_reopened_and_cancellation_releases_only_reservation(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    request, reservation, balance = _reserved_request(
        order_request_factory=order_request_factory,
        actor=inventory_actor,
        product=inventory_product,
        warehouse=inventory_warehouse,
        quantity="3",
        stock="7",
    )
    fulfillment = release_request_to_warehouse(
        commercial_request_id=request.pk,
        actor=inventory_actor,
        expected_request_version=request.version,
    ).fulfillment_order
    picking = fulfillment.picking_lists.get()
    picking = start_picking(
        picking_list_id=picking.pk,
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    line = picking.lines.get()
    picking = report_picking_discrepancy(
        picking_line_id=line.pk,
        discrepancy_type=PickingLine.DiscrepancyType.NOT_FOUND,
        reason="No estaba en la ubicación esperada",
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    assert picking.status == PickingList.Status.DISCREPANCY
    picking = reopen_picking_after_discrepancy(
        picking_list_id=picking.pk,
        actor=inventory_actor,
        expected_version=picking.version,
        reason="Producto localizado y reconteo autorizado",
    ).picking_list
    assert picking.status == PickingList.Status.IN_PROGRESS
    assert not picking.lines.get().discrepancy_type

    fulfillment.refresh_from_db()
    cancelled = cancel_fulfillment_before_dispatch(
        fulfillment_order_id=fulfillment.pk,
        actor=inventory_actor,
        expected_version=fulfillment.version,
        reason="Solicitud reprogramada antes del despacho",
    ).fulfillment_order
    balance.refresh_from_db()
    reservation.refresh_from_db()
    assert cancelled.status == FulfillmentOrder.Status.CANCELLED
    assert reservation.status == StockReservation.Status.RELEASED
    assert balance.physical_quantity == Decimal("7")
    assert balance.reserved_quantity == 0
    assert not StockMovement.objects.exists()


def test_cancellation_atomically_cancels_draft_and_ready_shipments(
    django_user_model,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    fulfillment, reservation, balance, _package, ready_shipment = _ready_shipment(
        django_user_model=django_user_model,
        order_request_factory=order_request_factory,
        actor=inventory_actor,
        product=inventory_product,
        warehouse=inventory_warehouse,
    )
    draft_shipment = create_shipment(
        fulfillment_order_id=fulfillment.pk,
        actor=inventory_actor,
        origin_warehouse=inventory_warehouse,
        shipment_type=Shipment.ShipmentType.COURIER,
    )
    fulfillment.refresh_from_db()

    result = cancel_fulfillment_before_dispatch(
        fulfillment_order_id=fulfillment.pk,
        actor=inventory_actor,
        expected_version=fulfillment.version,
        reason="Operación anulada antes de cualquier despacho",
    )
    repeated = cancel_fulfillment_before_dispatch(
        fulfillment_order_id=fulfillment.pk,
        actor=inventory_actor,
        expected_version=fulfillment.version,
        reason="Operación anulada antes de cualquier despacho",
    )

    ready_shipment.refresh_from_db()
    draft_shipment.refresh_from_db()
    reservation.refresh_from_db()
    balance.refresh_from_db()
    assert result.fulfillment_order.status == FulfillmentOrder.Status.CANCELLED
    assert repeated.already_applied
    assert ready_shipment.status == Shipment.Status.CANCELLED_BEFORE_DISPATCH
    assert draft_shipment.status == Shipment.Status.CANCELLED_BEFORE_DISPATCH
    assert reservation.status == StockReservation.Status.RELEASED
    assert balance.physical_quantity == Decimal("5")
    assert balance.reserved_quantity == Decimal("0")
    assert not StockMovement.objects.exists()


def test_close_fulfillment_after_dispatch_locks_and_validates_terminal_reservation(
    django_user_model,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    fulfillment, reservation, _balance, _package, shipment = _ready_shipment(
        django_user_model=django_user_model,
        order_request_factory=order_request_factory,
        actor=inventory_actor,
        product=inventory_product,
        warehouse=inventory_warehouse,
    )
    shipment = dispatch_shipment(
        shipment_id=shipment.pk,
        actor=inventory_actor,
        expected_version=shipment.version,
    ).shipment
    shipment = confirm_shipment_delivery(
        shipment_id=shipment.pk,
        actor=inventory_actor,
        expected_version=shipment.version,
        received_by_name="Recepción de prueba",
    ).shipment
    fulfillment.refresh_from_db()
    reservation.refresh_from_db()
    assert fulfillment.status == FulfillmentOrder.Status.DELIVERED
    assert reservation.status == StockReservation.Status.CONSUMED

    closed = close_fulfillment_order(
        fulfillment_order_id=fulfillment.pk,
        actor=inventory_actor,
        expected_version=fulfillment.version,
    )
    repeated = close_fulfillment_order(
        fulfillment_order_id=fulfillment.pk,
        actor=inventory_actor,
        expected_version=fulfillment.version,
    )

    assert closed.fulfillment_order.status == FulfillmentOrder.Status.CLOSED
    assert repeated.already_applied


def test_services_reject_a_warehouse_without_access(
    order_users,
    order_request_factory,
    inventory_product,
):
    from apps.warehouses.models import Warehouse

    warehouse = Warehouse.objects.create(
        code="NO-ACCESS-FUL",
        name="Almacén sin acceso fulfillment",
        warehouse_kind=Warehouse.WarehouseKind.GENERAL,
        allows_commercial_reservations=True,
    )
    _stock(inventory_product, warehouse, "3")
    admin = order_users["admin"]
    request = _approve(
        order_request_factory(
            actor=admin,
            advisor=admin,
            quantity=Decimal("3"),
        ),
        admin,
    )
    create_stock_reservation(
        commercial_request_id=request.pk,
        actor=admin,
        expected_request_version=request.version,
    )

    with pytest.raises(PermissionDenied):
        release_request_to_warehouse(
            commercial_request_id=request.pk,
            actor=order_users["warehouse_manager"],
            expected_request_version=request.version,
        )
    assert not FulfillmentOrder.objects.exists()


def test_models_block_direct_writes_and_integrity_command_is_read_only(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    request, _reservation, balance = _reserved_request(
        order_request_factory=order_request_factory,
        actor=inventory_actor,
        product=inventory_product,
        warehouse=inventory_warehouse,
    )
    fulfillment = release_request_to_warehouse(
        commercial_request_id=request.pk,
        actor=inventory_actor,
        expected_request_version=request.version,
    ).fulfillment_order
    picking = fulfillment.picking_lists.get()
    with pytest.raises(ValidationError, match="servicios"):
        picking.status = PickingList.Status.CANCELLED
        picking.save()
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        fulfillment.delete()

    before = (
        balance.physical_quantity,
        balance.reserved_quantity,
        FulfillmentOrder.objects.count(),
        PickingLine.objects.count(),
    )
    output = StringIO()
    call_command(
        "verify_fulfillment_integrity",
        fulfillment=fulfillment.pk,
        stdout=output,
    )
    balance.refresh_from_db()
    assert "Integridad de fulfillment correcta" in output.getvalue()
    assert (
        balance.physical_quantity,
        balance.reserved_quantity,
        FulfillmentOrder.objects.count(),
        PickingLine.objects.count(),
    ) == before


def test_integrity_keeps_verified_history_valid_after_access_revocation(
    order_users,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    admin = order_users["admin"]
    picker = order_users["warehouse_operator"]
    verifier = order_users["warehouse_manager"]
    request, _reservation, _balance = _reserved_request(
        order_request_factory=order_request_factory,
        actor=admin,
        product=inventory_product,
        warehouse=inventory_warehouse,
        quantity="2",
        stock="4",
    )
    fulfillment = release_request_to_warehouse(
        commercial_request_id=request.pk,
        actor=verifier,
        expected_request_version=request.version,
    ).fulfillment_order
    picking = fulfillment.picking_lists.get()
    picking = start_picking(
        picking_list_id=picking.pk,
        actor=picker,
        expected_version=picking.version,
    ).picking_list
    line = picking.lines.get()
    picking = record_picked_quantity(
        picking_line_id=line.pk,
        quantity=Decimal("2"),
        actor=picker,
        expected_version=picking.version,
    ).picking_list
    picking = complete_picking(
        picking_list_id=picking.pk,
        actor=picker,
        expected_version=picking.version,
    ).picking_list
    verify_picking(
        picking_list_id=picking.pk,
        actor=verifier,
        expected_version=picking.version,
    )
    for user in (picker, verifier):
        access = WarehouseUserAccess.objects.get(user=user, warehouse=inventory_warehouse)
        set_warehouse_user_access_active(
            actor=admin,
            access_id=access.pk,
            active=False,
            expected_version=access.version,
        )

    output = StringIO()
    call_command(
        "verify_fulfillment_integrity",
        fulfillment=fulfillment.pk,
        stdout=output,
    )
    assert "Integridad de fulfillment correcta" in output.getvalue()


def test_fulfillment_pages_render_and_release_requires_csrf(
    client,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    request, _reservation, _balance = _reserved_request(
        order_request_factory=order_request_factory,
        actor=inventory_actor,
        product=inventory_product,
        warehouse=inventory_warehouse,
        quantity="2",
        stock="4",
    )
    release_url = reverse("fulfillment:release-to-warehouse", args=(request.pk,))
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(inventory_actor)
    assert (
        csrf_client.post(
            release_url,
            {"expected_request_version": request.version},
        ).status_code
        == 403
    )
    assert not FulfillmentOrder.objects.exists()

    client.force_login(inventory_actor)
    assert client.get(reverse("fulfillment:list")).status_code == 200
    assert client.get(reverse("fulfillment:pending")).status_code == 200
    assert client.get(release_url).status_code == 200
    response = client.post(
        release_url,
        {"expected_request_version": request.version},
    )
    assert response.status_code == 302
    fulfillment = FulfillmentOrder.objects.get()
    picking = fulfillment.picking_lists.get()
    for url in (
        reverse("fulfillment:detail", args=(fulfillment.pk,)),
        reverse("fulfillment:picking-list"),
        reverse("fulfillment:picking-mine"),
        reverse("fulfillment:picking-detail", args=(picking.pk,)),
        reverse("fulfillment:packing", args=(fulfillment.pk,)),
    ):
        assert client.get(url).status_code == 200
