from dataclasses import dataclass, replace
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.utils import timezone

from apps.fulfillment.models import (
    FulfillmentOrder,
    Package,
    PackageItem,
    PickingLine,
    PickingList,
)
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
from apps.inventory.models import StockBalance, StockLedgerEntry, StockMovement
from apps.orders.models import CommercialRequest
from apps.orders.services import (
    approve_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
)
from apps.reservations.models import ReservationLedgerEntry, StockReservation
from apps.reservations.services import create_stock_reservation
from apps.shipping.models import DeliveryEvidence, ReservationConsumption, Shipment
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
class IntegrityContext:
    request: CommercialRequest
    reservation: StockReservation
    fulfillment: FulfillmentOrder
    picking: PickingList
    line: PickingLine
    balance: StockBalance
    package: Package | None = None
    shipment: Shipment | None = None


def _approve(request: CommercialRequest, actor) -> CommercialRequest:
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


def _build_released_context(
    *,
    actor,
    order_request_factory,
    product,
    warehouse,
    location,
    batch=None,
    quantity=Decimal("5"),
) -> IntegrityContext:
    warehouse.allows_commercial_reservations = True
    warehouse.save(update_fields=("allows_commercial_reservations", "updated_at"))
    balance = StockBalance.objects.create(
        product=product,
        warehouse=warehouse,
        location=location,
        batch=batch,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("100"),
    )
    request = _approve(
        order_request_factory(
            actor=actor,
            advisor=actor,
            product=product,
            quantity=quantity,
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
    return IntegrityContext(
        request=request,
        reservation=reservation,
        fulfillment=fulfillment,
        picking=picking,
        line=picking.lines.get(),
        balance=balance,
    )


def _advance_to_ready(
    context: IntegrityContext,
    *,
    actor,
    verifier,
    warehouse,
) -> IntegrityContext:
    picking = start_picking(
        picking_list_id=context.picking.pk,
        actor=actor,
        expected_version=context.picking.version,
    ).picking_list
    picking = record_picked_quantity(
        picking_line_id=context.line.pk,
        quantity=context.line.reserved_quantity_snapshot,
        actor=actor,
        expected_version=picking.version,
    ).picking_list
    picking = complete_picking(
        picking_list_id=picking.pk,
        actor=actor,
        expected_version=picking.version,
    ).picking_list
    picking = verify_picking(
        picking_list_id=picking.pk,
        actor=verifier,
        expected_version=picking.version,
        verification_notes="Verificación de integridad",
    ).picking_list
    context.fulfillment.refresh_from_db()
    package = create_package(
        fulfillment_order_id=context.fulfillment.pk,
        origin_warehouse_id=warehouse.pk,
        package_type=Package.PackageType.BOX,
        actor=actor,
        expected_version=context.fulfillment.version,
    ).package
    package = add_picking_line_to_package(
        package_id=package.pk,
        picking_line_id=context.line.pk,
        quantity=context.line.reserved_quantity_snapshot,
        actor=actor,
        expected_version=package.version,
    ).package
    package = seal_package(
        package_id=package.pk,
        actor=actor,
        expected_version=package.version,
        seal_number="CORE8-INTEGRITY",
    ).package
    context.fulfillment.refresh_from_db()
    complete_packing(
        fulfillment_order_id=context.fulfillment.pk,
        actor=actor,
        expected_version=context.fulfillment.version,
    )
    context.fulfillment.refresh_from_db()
    shipment = create_shipment(
        fulfillment_order_id=context.fulfillment.pk,
        actor=actor,
        origin_warehouse=warehouse,
        shipment_type=Shipment.ShipmentType.COMPANY_VEHICLE,
        driver_name="Operador de integridad",
        vehicle_plate="TST-008",
    )
    shipment = prepare_shipment_from_packages(
        shipment_id=shipment.pk,
        package_ids=[package.pk],
        actor=actor,
        expected_version=shipment.version,
    ).shipment
    context.line.refresh_from_db()
    return replace(
        context,
        fulfillment=FulfillmentOrder.objects.get(pk=context.fulfillment.pk),
        picking=PickingList.objects.get(pk=picking.pk),
        line=context.line,
        package=package,
        shipment=shipment,
    )


def _run_command(**options) -> str:
    output = StringIO()
    call_command("verify_fulfillment_integrity", stdout=output, **options)
    return output.getvalue()


def _run_corrupt_command(**options) -> tuple[str, str]:
    output = StringIO()
    errors = StringIO()
    with pytest.raises(CommandError) as exc_info:
        call_command(
            "verify_fulfillment_integrity",
            stdout=output,
            stderr=errors,
            **options,
        )
    return str(exc_info.value), errors.getvalue()


def _shipping_update(instance, **fields) -> None:
    for name, value in fields.items():
        setattr(instance, name, value)
    instance._shipping_service_write = True
    instance.save(update_fields=tuple(fields))


def _raw_update(instance, **fields) -> None:
    """Inject test-only corruption while preserving the public immutable APIs."""
    quote = connection.ops.quote_name
    table = quote(instance._meta.db_table)
    assignments = []
    values = []
    for name, value in fields.items():
        column = quote(instance._meta.get_field(name).column)
        assignments.append(f"{column} = %s")
        values.append(value)
    pk_column = quote(instance._meta.pk.column)
    values.append(instance.pk)
    with connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE {table} SET {', '.join(assignments)} WHERE {pk_column} = %s",
            values,
        )


def _raw_delete(instance) -> None:
    quote = connection.ops.quote_name
    table = quote(instance._meta.db_table)
    pk_column = quote(instance._meta.pk.column)
    with connection.cursor() as cursor:
        cursor.execute(f"DELETE FROM {table} WHERE {pk_column} = %s", [instance.pk])


@pytest.fixture
def integrity_verifier(django_user_model):
    return django_user_model.objects.create_superuser(
        username="integrity-verifier",
        email="integrity-verifier@example.invalid",
        password="TestPass!2468",
    )


@pytest.fixture
def ready_context(
    inventory_actor,
    integrity_verifier,
    inventory_product,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
):
    released = _build_released_context(
        actor=inventory_actor,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
    )
    return _advance_to_ready(
        released,
        actor=inventory_actor,
        verifier=integrity_verifier,
        warehouse=inventory_warehouse,
    )


def test_empty_scope_is_healthy():
    output = _run_command()

    assert "Integridad de fulfillment correcta" in output
    assert "0" in output


def test_healthy_delivered_flow_supports_every_filter_and_is_read_only(
    ready_context,
    inventory_actor,
    inventory_warehouse,
):
    dispatched = dispatch_shipment(
        shipment_id=ready_context.shipment.pk,
        actor=inventory_actor,
        expected_version=ready_context.shipment.version,
    ).shipment
    delivered = confirm_shipment_delivery(
        shipment_id=dispatched.pk,
        actor=inventory_actor,
        expected_version=dispatched.version,
        received_by_name="Recepción conforme",
    ).shipment
    add_delivery_evidence(
        shipment_id=delivered.pk,
        actor=inventory_actor,
        evidence_type=DeliveryEvidence.EvidenceType.RECEIPT,
        reference_text="Constancia externa CORE8-001",
    )
    consumption = ReservationConsumption.objects.get()
    ready_context.balance.refresh_from_db()
    snapshot = (
        ready_context.balance.physical_quantity,
        ready_context.balance.reserved_quantity,
        StockMovement.objects.count(),
        StockLedgerEntry.objects.count(),
        ReservationLedgerEntry.objects.count(),
        ReservationConsumption.objects.count(),
    )
    filters = (
        {},
        {"fulfillment": ready_context.fulfillment.pk},
        {"picking": ready_context.picking.pk},
        {"shipment": delivered.pk},
        {"request": ready_context.request.pk},
        {"reservation": ready_context.reservation.pk},
        {"warehouse": f" {inventory_warehouse.code.lower()} "},
    )

    for command_filter in filters:
        assert "Integridad de fulfillment correcta" in _run_command(**command_filter)

    ready_context.balance.refresh_from_db()
    assert consumption.reservation_ledger_entry.event_type == (
        ReservationLedgerEntry.EventType.CONSUMED
    )
    assert (
        ready_context.balance.physical_quantity,
        ready_context.balance.reserved_quantity,
        StockMovement.objects.count(),
        StockLedgerEntry.objects.count(),
        ReservationLedgerEntry.objects.count(),
        ReservationConsumption.objects.count(),
    ) == snapshot


@pytest.mark.parametrize(
    "command_filter",
    (
        {"fulfillment": 999_999_901},
        {"picking": 999_999_902},
        {"shipment": 999_999_903},
        {"request": 999_999_904},
        {"reservation": 999_999_905},
        {"warehouse": "WH-NOT-FOUND-CORE8"},
    ),
)
def test_unknown_filter_identity_is_rejected(command_filter):
    with pytest.raises(CommandError, match="No existe"):
        call_command("verify_fulfillment_integrity", **command_filter)


def test_operational_picking_accepts_global_operator(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
):
    context = _build_released_context(
        actor=inventory_actor,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
    )
    start_picking(
        picking_list_id=context.picking.pk,
        actor=inventory_actor,
        expected_version=context.picking.version,
    )

    assert "Integridad de fulfillment correcta" in _run_command(fulfillment=context.fulfillment.pk)

    inventory_warehouse.is_active = False
    inventory_warehouse.save(update_fields=("is_active", "updated_at"))
    _, errors = _run_corrupt_command(fulfillment=context.fulfillment.pk)
    assert f"{context.picking.picking_number}: almac" in errors
    assert "inactivo" in errors


def test_operational_picking_requires_active_operate_access(
    order_users,
    inventory_product,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
):
    admin = order_users["admin"]
    operator = order_users["warehouse_operator"]
    context = _build_released_context(
        actor=admin,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
    )
    start_picking(
        picking_list_id=context.picking.pk,
        actor=operator,
        expected_version=context.picking.version,
    )
    access = WarehouseUserAccess.objects.get(user=operator, warehouse=inventory_warehouse)
    assert "Integridad de fulfillment correcta" in _run_command(fulfillment=context.fulfillment.pk)

    WarehouseUserAccess.objects.filter(pk=access.pk).service_update(
        access_level=WarehouseUserAccess.AccessLevel.VIEW
    )
    _, errors = _run_corrupt_command(fulfillment=context.fulfillment.pk)
    assert "OPERATE" in errors

    WarehouseUserAccess.objects.filter(pk=access.pk).service_update(
        access_level=WarehouseUserAccess.AccessLevel.OPERATE
    )
    operator.is_active = False
    operator.save(update_fields=("is_active",))
    _, errors = _run_corrupt_command(fulfillment=context.fulfillment.pk)
    assert "Accesos activos" in errors


def test_inactive_warehouse_is_detected_in_access_packing_and_shipping(
    ready_context,
    order_users,
    inventory_warehouse,
):
    assert (
        order_users["warehouse_manager"]
        .warehouse_accesses.filter(
            warehouse=inventory_warehouse,
            is_active=True,
        )
        .exists()
    )
    inventory_warehouse.is_active = False
    inventory_warehouse.save(update_fields=("is_active", "updated_at"))

    message, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)

    assert "3" in message
    assert "Accesos activos" in errors
    assert ready_context.package.package_code in errors
    assert ready_context.shipment.shipment_number in errors


def test_fulfillment_detects_request_and_reservation_mismatch(
    ready_context,
    inventory_actor,
    inventory_warehouse,
    order_request_factory,
):
    request = ready_context.request
    request.status = CommercialRequest.Status.DRAFT
    request._workflow_write = True
    request.save(update_fields=("status",))
    _, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)
    assert "solicitud comercial no aprobada" in errors

    request.status = CommercialRequest.Status.APPROVED
    request._workflow_write = True
    request.save(update_fields=("status",))
    other_request = _approve(
        order_request_factory(
            actor=inventory_actor,
            advisor=inventory_actor,
            quantity=Decimal("2"),
        ),
        inventory_actor,
    )
    other_reservation = create_stock_reservation(
        commercial_request_id=other_request.pk,
        actor=inventory_actor,
        expected_request_version=other_request.version,
        preferred_warehouse_id=inventory_warehouse.pk,
        allow_cross_warehouse=False,
    ).reservation
    FulfillmentOrder.objects.filter(pk=ready_context.fulfillment.pk).service_update(
        reservation_id=other_reservation.pk
    )

    _, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)
    assert "reserva de otra solicitud" in errors
    assert "asignaci" in errors and "otra reserva" in errors


def test_fulfillment_detects_advanced_and_terminal_state_corruption(ready_context):
    PickingList.objects.filter(pk=ready_context.picking.pk).service_update(
        status=PickingList.Status.PICKED
    )
    Package.objects.filter(pk=ready_context.package.pk).service_update(status=Package.Status.OPEN)
    _, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)
    assert "estado avanzado con picking no verificado" in errors
    assert "estado avanzado con paquete abierto" in errors

    PickingList.objects.filter(pk=ready_context.picking.pk).service_update(
        status=PickingList.Status.VERIFIED
    )
    Package.objects.filter(pk=ready_context.package.pk).service_update(status=Package.Status.SEALED)
    FulfillmentOrder.objects.filter(pk=ready_context.fulfillment.pk).service_update(
        status=FulfillmentOrder.Status.CLOSED
    )
    _, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)
    assert "cierre sin timestamp o actor" in errors
    assert "cerrado sin entrega completa" in errors

    FulfillmentOrder.objects.filter(pk=ready_context.fulfillment.pk).service_update(
        status=FulfillmentOrder.Status.CANCELLED
    )
    _, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)
    assert "cancelaci" in errors


def test_picking_metadata_dimensions_quality_and_discrepancy_are_checked(
    ready_context,
    second_inventory_warehouse,
):
    PickingList.objects.filter(pk=ready_context.picking.pk).service_update(
        assigned_to_id=None,
        started_at=None,
        started_by_id=None,
        completed_at=None,
        completed_by_id=None,
        verified_at=None,
        verified_by_id=None,
    )
    PickingLine.objects.filter(pk=ready_context.line.pk).service_update(
        warehouse_id=second_inventory_warehouse.pk,
        quality_status=QualityStatus.QUARANTINE,
        discrepancy_type=PickingLine.DiscrepancyType.OTHER,
        discrepancy_reason="",
        verified_by_id=None,
    )

    _, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)

    assert "estado asignado sin operador" in errors
    assert "inicio incompleto" in errors
    assert "finalizaci" in errors
    assert "verificaci" in errors
    assert "dimensiones diferentes" in errors
    assert "almac" in errors and "distinto de la lista" in errors
    assert "discrepancia sin tipo o motivo" in errors
    assert "calidad no liberada" in errors


def test_inactive_batch_pending_dispatch_is_rejected(
    inventory_actor,
    integrity_verifier,
    batch_product,
    active_batch,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
):
    context = _advance_to_ready(
        _build_released_context(
            actor=inventory_actor,
            order_request_factory=order_request_factory,
            product=batch_product,
            warehouse=inventory_warehouse,
            location=inventory_location,
            batch=active_batch,
        ),
        actor=inventory_actor,
        verifier=integrity_verifier,
        warehouse=inventory_warehouse,
    )
    _raw_update(active_batch, is_active=False)

    _, errors = _run_corrupt_command(fulfillment=context.fulfillment.pk)

    assert "lote vencido o inactivo pendiente de despacho" in errors


def test_packing_detects_wrong_dimensions_overpacking_and_incomplete_packages(
    ready_context,
    inventory_actor,
    batch_product,
    inventory_warehouse,
):
    item = ready_context.package.items.get()
    PackageItem.objects.filter(pk=item.pk).service_update(
        product_id=batch_product.pk,
        quantity=Decimal("6"),
    )
    empty_sealed = Package(
        fulfillment_order=ready_context.fulfillment,
        origin_warehouse=inventory_warehouse,
        package_number=2,
        package_type=Package.PackageType.BOX,
        status=Package.Status.SEALED,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    empty_sealed._fulfillment_service_write = True
    empty_sealed.save()
    incomplete_dispatch = Package(
        fulfillment_order=ready_context.fulfillment,
        origin_warehouse=inventory_warehouse,
        package_number=3,
        package_type=Package.PackageType.BOX,
        status=Package.Status.DISPATCHED,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    incomplete_dispatch._fulfillment_service_write = True
    incomplete_dispatch.save()

    _, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)

    assert "dimensiones diferentes del picking" in errors
    assert "supera verificado" in errors
    assert f"{empty_sealed.package_code}: sellado incompleto" in errors
    assert f"{incomplete_dispatch.package_code}: despacho incompleto" in errors


def test_shipping_detects_links_lines_and_incomplete_operational_states(
    ready_context,
    inventory_actor,
    inventory_warehouse,
    second_inventory_warehouse,
):
    Package.objects.filter(pk=ready_context.package.pk).service_update(
        origin_warehouse_id=second_inventory_warehouse.pk
    )
    shipment_line = ready_context.shipment.lines.get()
    _shipping_update(
        shipment_line,
        quality_status=QualityStatus.QUARANTINE,
        quantity=Decimal("6"),
    )
    empty_ready = Shipment.objects.create(
        fulfillment_order=ready_context.fulfillment,
        origin_warehouse=inventory_warehouse,
        shipment_type=Shipment.ShipmentType.COURIER,
        status=Shipment.Status.READY,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    incomplete_delivery = Shipment.objects.create(
        fulfillment_order=ready_context.fulfillment,
        origin_warehouse=inventory_warehouse,
        shipment_type=Shipment.ShipmentType.CUSTOMER_PICKUP,
        status=Shipment.Status.DELIVERED,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )

    _, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)

    assert "paquete de otro fulfillment o almac" in errors
    assert "dimensiones diferentes de la reserva" in errors
    assert "cantidad fuera de lo embalado" in errors
    assert f"{empty_ready.shipment_number}: preparado sin paquetes" in errors
    assert f"{incomplete_delivery.shipment_number}: despacho sin timestamp" in errors
    assert f"{incomplete_delivery.shipment_number}: entrega incompleta" in errors


def test_inventory_consumption_before_dispatch_is_detected(ready_context, inventory_actor):
    dispatched = dispatch_shipment(
        shipment_id=ready_context.shipment.pk,
        actor=inventory_actor,
        expected_version=ready_context.shipment.version,
    ).shipment
    _shipping_update(dispatched, status=Shipment.Status.READY)

    _, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)

    assert "inventario consumido antes del despacho" in errors


def test_dispatched_line_requires_a_physical_movement(ready_context, inventory_actor):
    _shipping_update(
        ready_context.shipment,
        status=Shipment.Status.DISPATCHED,
        dispatched_at=timezone.now(),
        dispatched_by=inventory_actor,
    )

    _, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)

    assert "despacho sin movimiento f" in errors


def test_physical_and_reservation_ledger_corruption_is_detected(
    ready_context,
    inventory_actor,
):
    dispatch_shipment(
        shipment_id=ready_context.shipment.pk,
        actor=inventory_actor,
        expected_version=ready_context.shipment.version,
    )
    consumption = ReservationConsumption.objects.select_related(
        "shipment_line__stock_movement_line__movement",
        "shipment_line__stock_movement_line",
        "reservation_ledger_entry",
    ).get()
    movement = consumption.shipment_line.stock_movement_line.movement
    stock_ledger = StockLedgerEntry.objects.get(
        movement_line=consumption.shipment_line.stock_movement_line
    )
    StockMovement.objects.filter(pk=movement.pk).update(status=StockMovement.Status.DRAFT)
    _raw_update(stock_ledger, quantity_delta=Decimal("-4"))
    _raw_update(
        consumption.reservation_ledger_entry,
        event_type=ReservationLedgerEntry.EventType.RELEASED,
    )

    _, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)

    assert "movimiento f" in errors and "incoherente" in errors
    assert "kardex f" in errors
    assert "ledger de reserva incoherente" in errors


def test_missing_stock_ledger_and_reservation_consumption_are_detected(
    ready_context,
    inventory_actor,
):
    dispatch_shipment(
        shipment_id=ready_context.shipment.pk,
        actor=inventory_actor,
        expected_version=ready_context.shipment.version,
    )
    consumption = ReservationConsumption.objects.select_related(
        "shipment_line__stock_movement_line"
    ).get()
    stock_ledger = StockLedgerEntry.objects.get(
        movement_line=consumption.shipment_line.stock_movement_line
    )
    _raw_delete(stock_ledger)
    _raw_delete(consumption)

    _, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)

    assert "kardex f" in errors and "ausente" in errors
    assert "consumo de reserva ausente" in errors


def test_incoherent_consumption_quantity_is_detected(ready_context, inventory_actor):
    dispatch_shipment(
        shipment_id=ready_context.shipment.pk,
        actor=inventory_actor,
        expected_version=ready_context.shipment.version,
    )
    consumption = ReservationConsumption.objects.get()
    _raw_update(consumption, quantity=Decimal("4"))

    _, errors = _run_corrupt_command(fulfillment=ready_context.fulfillment.pk)

    assert "consumo de reserva ausente o incoherente" in errors


def test_missing_delivery_evidence_file_is_detected(ready_context, inventory_actor):
    dispatched = dispatch_shipment(
        shipment_id=ready_context.shipment.pk,
        actor=inventory_actor,
        expected_version=ready_context.shipment.version,
    ).shipment
    evidence = DeliveryEvidence(
        shipment=dispatched,
        evidence_type=DeliveryEvidence.EvidenceType.SIGNED_DOCUMENT,
        file="delivery_evidence/definitely-missing-core8.pdf",
        uploaded_by=inventory_actor,
    )
    evidence._shipping_service_write = True
    evidence.save()

    _, errors = _run_corrupt_command(shipment=dispatched.pk)

    assert f"Evidencia {evidence.pk}: archivo no encontrado" in errors
