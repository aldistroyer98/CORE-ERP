from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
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
    FulfillmentConcurrencyError,
    FulfillmentTransitionError,
    add_picking_line_to_package,
    assign_picking_list,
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
from apps.inventory.models import StockBalance
from apps.orders.models import CommercialRequest
from apps.orders.services import (
    approve_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
)
from apps.reservations.models import StockReservation, StockReservationAllocation
from apps.reservations.services import create_stock_reservation
from apps.traceability.models import QualityStatus

pytestmark = pytest.mark.django_db


@dataclass
class EdgeContext:
    request: CommercialRequest
    reservation: StockReservation
    allocation: StockReservationAllocation
    balance: StockBalance
    fulfillment: FulfillmentOrder | None = None
    picking: PickingList | None = None
    line: PickingLine | None = None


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


def _build_reserved(
    *,
    actor,
    order_request_factory,
    product,
    warehouse,
    location=None,
    batch=None,
    serial_number=None,
    requested=Decimal("5"),
    physical=Decimal("10"),
    allow_partial=False,
) -> EdgeContext:
    warehouse.allows_commercial_reservations = True
    warehouse.save(update_fields=("allows_commercial_reservations", "updated_at"))
    balance = StockBalance.objects.create(
        product=product,
        warehouse=warehouse,
        location=location,
        batch=batch,
        serial_number=serial_number,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=physical,
    )
    commercial_request = _approve(
        order_request_factory(
            actor=actor,
            advisor=actor,
            product=product,
            quantity=requested,
        ),
        actor,
    )
    reservation = create_stock_reservation(
        commercial_request_id=commercial_request.pk,
        actor=actor,
        expected_request_version=commercial_request.version,
        preferred_warehouse_id=warehouse.pk,
        allow_cross_warehouse=False,
        allow_partial=allow_partial,
    ).reservation
    allocation = reservation.lines.get().allocations.get()
    return EdgeContext(
        request=commercial_request,
        reservation=reservation,
        allocation=allocation,
        balance=balance,
    )


def _release(context: EdgeContext, actor, **options) -> EdgeContext:
    result = release_request_to_warehouse(
        commercial_request_id=context.request.pk,
        actor=actor,
        expected_request_version=context.request.version,
        **options,
    )
    context.fulfillment = result.fulfillment_order
    context.picking = context.fulfillment.picking_lists.get()
    context.line = context.picking.lines.get()
    return context


def _to_picked(context: EdgeContext, actor) -> EdgeContext:
    context.picking = start_picking(
        picking_list_id=context.picking.pk,
        actor=actor,
        expected_version=context.picking.version,
    ).picking_list
    context.picking = record_picked_quantity(
        picking_line_id=context.line.pk,
        quantity=context.line.reserved_quantity_snapshot,
        actor=actor,
        expected_version=context.picking.version,
    ).picking_list
    context.picking = complete_picking(
        picking_list_id=context.picking.pk,
        actor=actor,
        expected_version=context.picking.version,
    ).picking_list
    context.line.refresh_from_db()
    context.fulfillment.refresh_from_db()
    return context


def _to_verified(context: EdgeContext, actor, verifier) -> EdgeContext:
    _to_picked(context, actor)
    context.picking = verify_picking(
        picking_list_id=context.picking.pk,
        actor=verifier,
        expected_version=context.picking.version,
    ).picking_list
    context.line.refresh_from_db()
    context.fulfillment.refresh_from_db()
    return context


def _create_open_package(context: EdgeContext, actor, warehouse) -> Package:
    context.fulfillment.refresh_from_db()
    return create_package(
        fulfillment_order_id=context.fulfillment.pk,
        origin_warehouse_id=warehouse.pk,
        package_type=Package.PackageType.BOX,
        actor=actor,
        expected_version=context.fulfillment.version,
    ).package


def _raw_update(instance, **fields) -> None:
    quote = connection.ops.quote_name
    table = quote(instance._meta.db_table)
    assignments = []
    values = []
    for field_name, value in fields.items():
        assignments.append(f"{quote(instance._meta.get_field(field_name).column)} = %s")
        values.append(value)
    values.append(instance.pk)
    with connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE {table} SET {', '.join(assignments)} "
            f"WHERE {quote(instance._meta.pk.column)} = %s",
            values,
        )


@pytest.fixture
def edge_verifier(django_user_model):
    return django_user_model.objects.create_superuser(
        username="fulfillment-edge-verifier",
        email="fulfillment-edge-verifier@example.invalid",
        password="TestPass!2468",
    )


@pytest.fixture
def released_context(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
):
    return _release(
        _build_reserved(
            actor=inventory_actor,
            order_request_factory=order_request_factory,
            product=inventory_product,
            warehouse=inventory_warehouse,
            location=inventory_location,
        ),
        inventory_actor,
    )


def test_operational_querysets_and_direct_inserts_are_protected(
    released_context,
    inventory_actor,
    inventory_warehouse,
):
    with pytest.raises(ValidationError, match="servicios"):
        FulfillmentOrder.objects.filter(pk=released_context.fulfillment.pk).update(version=2)
    with pytest.raises(ValidationError, match="historial"):
        PickingList.objects.filter(pk=released_context.picking.pk).delete()

    package = Package(
        fulfillment_order=released_context.fulfillment,
        origin_warehouse=inventory_warehouse,
        package_number=1,
        package_type=Package.PackageType.BOX,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    with pytest.raises(ValidationError, match="servicios"):
        package.save()

    package._fulfillment_service_write = True
    package.save()
    assert not hasattr(package, "_fulfillment_service_write")
    Package.objects.filter(pk=package.pk).service_update(notes="Cambio interno autorizado")
    package.refresh_from_db()
    assert package.notes == "Cambio interno autorizado"

    item = PackageItem(
        package=package,
        picking_line=released_context.line,
        product=released_context.line.product,
        quantity=Decimal("1"),
    )
    with pytest.raises(ValidationError, match="servicios"):
        item.save()
    with pytest.raises(ValidationError, match="servicios"):
        PackageItem.objects.all().update(quantity=Decimal("2"))


def test_terminal_and_delete_guards_cover_every_operational_model(
    released_context,
    inventory_actor,
    inventory_warehouse,
):
    package = Package(
        fulfillment_order=released_context.fulfillment,
        origin_warehouse=inventory_warehouse,
        package_number=1,
        package_type=Package.PackageType.BOX,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    package._fulfillment_service_write = True
    package.save()
    item = PackageItem(
        package=package,
        picking_line=released_context.line,
        product=released_context.line.product,
        quantity=Decimal("1"),
    )
    item._fulfillment_service_write = True
    item.save()

    with pytest.raises(ValidationError, match="contenido"):
        package.delete()
    with pytest.raises(ValidationError, match="servicios"):
        item.delete()

    Package.objects.filter(pk=package.pk).service_update(status=Package.Status.SEALED)
    item = PackageItem.objects.select_related("package").get(pk=item.pk)
    item._fulfillment_service_write = True
    with pytest.raises(ValidationError, match="sellado o despachado"):
        item.delete()
    Package.objects.filter(pk=package.pk).service_update(status=Package.Status.OPEN)
    item = PackageItem.objects.select_related("package").get(pk=item.pk)
    item._fulfillment_service_write = True
    item.delete()
    with pytest.raises(ValidationError, match="no se eliminan"):
        package.delete()

    FulfillmentOrder.objects.filter(pk=released_context.fulfillment.pk).service_update(
        status=FulfillmentOrder.Status.CANCELLED
    )
    fulfillment = FulfillmentOrder.objects.get(pk=released_context.fulfillment.pk)
    fulfillment._fulfillment_service_write = True
    with pytest.raises(ValidationError, match="terminales"):
        fulfillment.save()
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        fulfillment.delete()

    PickingList.objects.filter(pk=released_context.picking.pk).service_update(
        status=PickingList.Status.CANCELLED
    )
    picking = PickingList.objects.get(pk=released_context.picking.pk)
    picking._fulfillment_service_write = True
    with pytest.raises(ValidationError, match="terminales"):
        picking.save()
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        picking.delete()

    PickingList.objects.filter(pk=picking.pk).service_update(status=PickingList.Status.VERIFIED)
    line = PickingLine.objects.get(pk=released_context.line.pk)
    line._fulfillment_service_write = True
    with pytest.raises(ValidationError, match="inmutables"):
        line.save()
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        line.delete()

    Package.objects.filter(pk=package.pk).service_update(status=Package.Status.DISPATCHED)
    package.refresh_from_db()
    package._fulfillment_service_write = True
    with pytest.raises(ValidationError, match="despachados"):
        package.save()


def test_fulfillment_and_picking_list_clean_report_all_invalid_fields(
    released_context,
    inventory_actor,
    inventory_warehouse,
):
    released_context.request.status = CommercialRequest.Status.DRAFT
    released_context.reservation.commercial_request_id = released_context.request.pk + 1000
    inventory_actor.is_active = False
    candidate = FulfillmentOrder(
        commercial_request=released_context.request,
        reservation=released_context.reservation,
        priority_snapshot=released_context.request.priority,
        requested_delivery_date_snapshot=released_context.request.requested_delivery_date,
        allow_partial_fulfillment=True,
        partial_fulfillment_reason=" ",
        released_at=timezone.now(),
        released_by=inventory_actor,
        version=0,
    )

    with pytest.raises(ValidationError) as exc_info:
        candidate.clean()
    assert set(exc_info.value.message_dict) == {
        "version",
        "commercial_request",
        "reservation",
        "partial_fulfillment_reason",
        "released_by",
    }
    assert candidate.fulfillment_number == "FUL-NUEVA"
    assert not candidate.is_terminal

    inventory_warehouse.is_active = False
    picking = PickingList(
        fulfillment_order=released_context.fulfillment,
        warehouse=inventory_warehouse,
        wave_number=0,
        version=0,
        assigned_to=inventory_actor,
    )
    with pytest.raises(ValidationError) as exc_info:
        picking.clean()
    assert set(exc_info.value.message_dict) == {
        "wave_number",
        "version",
        "warehouse",
        "assigned_to",
    }
    assert picking.picking_number == "PCK-NUEVA"


def test_picking_line_clean_validates_dimensions_quantities_and_location(
    released_context,
    batch_product,
    active_batch,
    active_serial,
    second_inventory_warehouse,
    inventory_location,
):
    line = PickingLine(
        picking_list=released_context.picking,
        reservation_allocation=released_context.allocation,
        commercial_request_line=released_context.line.commercial_request_line,
        product=batch_product,
        warehouse=second_inventory_warehouse,
        location=inventory_location,
        batch=active_batch,
        serial_number=active_serial,
        quality_status=QualityStatus.QUARANTINE,
        reserved_quantity_snapshot=Decimal("0"),
        picked_quantity=Decimal("-1"),
        verified_quantity=Decimal("-1"),
        discrepancy_type=PickingLine.DiscrepancyType.OTHER,
        discrepancy_reason="",
    )

    with pytest.raises(ValidationError) as exc_info:
        line.clean()
    errors = exc_info.value.message_dict
    assert {
        "product",
        "warehouse",
        "location",
        "batch",
        "serial_number",
        "quality_status",
        "reserved_quantity_snapshot",
        "picked_quantity",
        "verified_quantity",
        "discrepancy_reason",
    } <= set(errors)

    line.reserved_quantity_snapshot = Decimal("1")
    line.picked_quantity = Decimal("2")
    line.verified_quantity = Decimal("3")
    line.serial_number = None
    with pytest.raises(ValidationError) as exc_info:
        line.clean()
    assert "No se puede recoger" in exc_info.value.message_dict["picked_quantity"][0]
    assert "entre cero" in exc_info.value.message_dict["verified_quantity"][0]
    assert line.remaining_to_pick == Decimal("0")


def test_package_and_item_clean_validate_shape_state_and_dimensions(
    released_context,
    inventory_actor,
    inventory_warehouse,
    second_inventory_warehouse,
    batch_product,
    active_batch,
    active_serial,
):
    inventory_warehouse.is_active = False
    package = Package(
        fulfillment_order=released_context.fulfillment,
        origin_warehouse=inventory_warehouse,
        package_number=0,
        package_type=Package.PackageType.BOX,
        weight_kg=Decimal("0"),
        length_cm=Decimal("-1"),
        width_cm=Decimal("0"),
        height_cm=Decimal("-2"),
        version=0,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    with pytest.raises(ValidationError) as exc_info:
        package.clean()
    assert set(exc_info.value.message_dict) == {
        "package_number",
        "version",
        "weight_kg",
        "length_cm",
        "width_cm",
        "height_cm",
        "origin_warehouse",
    }
    assert Package().package_code == "PKG-NUEVO"

    item_package = Package(
        fulfillment_order=released_context.fulfillment,
        origin_warehouse=second_inventory_warehouse,
        package_number=1,
        package_type=Package.PackageType.BOX,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    item_package._fulfillment_service_write = True
    item_package.save()
    item_package.status = Package.Status.SEALED
    item_package.fulfillment_order_id = released_context.fulfillment.pk + 1000
    item = PackageItem(
        package=item_package,
        picking_line=released_context.line,
        product=batch_product,
        batch=active_batch,
        serial_number=active_serial,
        quantity=Decimal("2"),
    )
    with pytest.raises(ValidationError) as exc_info:
        item.clean()
    assert {
        "package",
        "picking_line",
        "product",
        "batch",
        "serial_number",
        "quantity",
    } <= set(exc_info.value.message_dict)


def test_release_rejects_unapproved_request_and_approved_request_without_reservation(
    inventory_actor,
    order_request_factory,
):
    draft = order_request_factory(actor=inventory_actor, advisor=inventory_actor)
    with pytest.raises(FulfillmentTransitionError, match="aprobada"):
        release_request_to_warehouse(
            commercial_request_id=draft.pk,
            actor=inventory_actor,
            expected_request_version=draft.version,
        )

    approved = _approve(
        order_request_factory(actor=inventory_actor, advisor=inventory_actor),
        inventory_actor,
    )
    with pytest.raises(FulfillmentTransitionError, match="reserva activa"):
        release_request_to_warehouse(
            commercial_request_id=approved.pk,
            actor=inventory_actor,
            expected_request_version=approved.version,
        )


def test_release_rejects_expired_partial_empty_and_ineligible_allocations(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
):
    expired = _build_reserved(
        actor=inventory_actor,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
    )
    StockReservation.objects.filter(pk=expired.reservation.pk).service_update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    with pytest.raises(FulfillmentTransitionError, match="vencida"):
        _release(expired, inventory_actor)


def test_release_requires_partial_authorization_and_reason(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
):
    context = _build_reserved(
        actor=inventory_actor,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
        requested=Decimal("5"),
        physical=Decimal("2"),
        allow_partial=True,
    )
    with pytest.raises(FulfillmentTransitionError, match="autorizaci"):
        _release(context, inventory_actor)
    with pytest.raises(ValidationError, match="motivo"):
        _release(
            context,
            inventory_actor,
            allow_partial_reservation=True,
            partial_reason=" ",
        )


@pytest.mark.parametrize("corruption", ("inactive", "ineligible"))
def test_release_rejects_unusable_allocations(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
    corruption,
):
    context = _build_reserved(
        actor=inventory_actor,
        order_request_factory=order_request_factory,
        product=inventory_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
    )
    if corruption == "inactive":
        StockReservationAllocation.objects.filter(pk=context.allocation.pk).service_update(
            status=StockReservationAllocation.Status.RELEASED
        )
        expected = "asignaciones activas"
        release_options = {
            "allow_partial_reservation": True,
            "partial_reason": "Asignación inactiva inyectada por la prueba",
        }
    else:
        _raw_update(inventory_product, is_active=False)
        expected = "elegibilidad"
        release_options = {}

    with pytest.raises((FulfillmentTransitionError, ValidationError), match=expected):
        _release(context, inventory_actor, **release_options)


def test_assign_and_start_cover_stale_invalid_and_idempotent_paths(
    released_context,
    inventory_actor,
    edge_verifier,
):
    with pytest.raises(FulfillmentConcurrencyError, match="versi"):
        assign_picking_list(
            picking_list_id=released_context.picking.pk,
            assigned_to=inventory_actor,
            actor=inventory_actor,
            expected_version=released_context.picking.version + 1,
        )
    assigned = assign_picking_list(
        picking_list_id=released_context.picking.pk,
        assigned_to=inventory_actor,
        actor=inventory_actor,
        expected_version=released_context.picking.version,
    ).picking_list
    repeated = assign_picking_list(
        picking_list_id=assigned.pk,
        assigned_to=inventory_actor,
        actor=inventory_actor,
        expected_version=1,
    )
    assert repeated.already_applied

    with pytest.raises(PermissionDenied, match="otro operador"):
        start_picking(
            picking_list_id=assigned.pk,
            actor=edge_verifier,
            expected_version=assigned.version,
        )
    started = start_picking(
        picking_list_id=assigned.pk,
        actor=inventory_actor,
        expected_version=assigned.version,
    ).picking_list
    assert start_picking(
        picking_list_id=started.pk,
        actor=inventory_actor,
        expected_version=1,
    ).already_applied
    with pytest.raises(FulfillmentTransitionError, match="estado actual"):
        assign_picking_list(
            picking_list_id=started.pk,
            assigned_to=edge_verifier,
            actor=inventory_actor,
            expected_version=started.version,
        )


def test_record_and_discrepancy_cover_bounds_states_and_idempotency(
    released_context,
    inventory_actor,
):
    picking = start_picking(
        picking_list_id=released_context.picking.pk,
        actor=inventory_actor,
        expected_version=released_context.picking.version,
    ).picking_list
    for invalid_quantity in (Decimal("-1"), Decimal("6")):
        with pytest.raises(ValidationError, match="entre cero"):
            record_picked_quantity(
                picking_line_id=released_context.line.pk,
                quantity=invalid_quantity,
                actor=inventory_actor,
                expected_version=picking.version,
            )
    picking = record_picked_quantity(
        picking_line_id=released_context.line.pk,
        quantity=Decimal("5"),
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    assert record_picked_quantity(
        picking_line_id=released_context.line.pk,
        quantity=Decimal("5"),
        actor=inventory_actor,
        expected_version=picking.version,
    ).already_applied

    with pytest.raises(ValidationError, match="tipo"):
        report_picking_discrepancy(
            picking_line_id=released_context.line.pk,
            discrepancy_type="NOT-A-TYPE",
            reason="Conteo distinto",
            actor=inventory_actor,
            expected_version=picking.version,
        )
    with pytest.raises(ValidationError, match="motivo"):
        report_picking_discrepancy(
            picking_line_id=released_context.line.pk,
            discrepancy_type=PickingLine.DiscrepancyType.OTHER,
            reason=" ",
            actor=inventory_actor,
            expected_version=picking.version,
        )
    discrepancy = report_picking_discrepancy(
        picking_line_id=released_context.line.pk,
        discrepancy_type=PickingLine.DiscrepancyType.OTHER,
        reason="Diferencia controlada",
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    assert report_picking_discrepancy(
        picking_line_id=released_context.line.pk,
        discrepancy_type=PickingLine.DiscrepancyType.OTHER,
        reason="Diferencia controlada",
        actor=inventory_actor,
        expected_version=1,
    ).already_applied
    with pytest.raises(FulfillmentTransitionError, match="en curso"):
        record_picked_quantity(
            picking_line_id=released_context.line.pk,
            quantity=Decimal("5"),
            actor=inventory_actor,
            expected_version=discrepancy.version,
        )


def test_complete_and_reopen_cover_incomplete_changed_and_invalid_states(
    released_context,
    inventory_actor,
):
    picking = start_picking(
        picking_list_id=released_context.picking.pk,
        actor=inventory_actor,
        expected_version=released_context.picking.version,
    ).picking_list
    with pytest.raises(FulfillmentTransitionError, match="completamente"):
        complete_picking(
            picking_list_id=picking.pk,
            actor=inventory_actor,
            expected_version=picking.version,
        )

    PickingLine.objects.filter(pk=released_context.line.pk).service_update(
        discrepancy_type=PickingLine.DiscrepancyType.OTHER,
        discrepancy_reason="Pendiente",
    )
    with pytest.raises(FulfillmentTransitionError, match="discrepancias"):
        complete_picking(
            picking_list_id=picking.pk,
            actor=inventory_actor,
            expected_version=picking.version,
        )
    PickingLine.objects.filter(pk=released_context.line.pk).service_update(
        discrepancy_type="",
        discrepancy_reason="",
    )
    picking = record_picked_quantity(
        picking_line_id=released_context.line.pk,
        quantity=Decimal("5"),
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    StockReservationAllocation.objects.filter(pk=released_context.allocation.pk).service_update(
        status=StockReservationAllocation.Status.RELEASED
    )
    with pytest.raises(FulfillmentTransitionError, match="reserva activa cambi"):
        complete_picking(
            picking_list_id=picking.pk,
            actor=inventory_actor,
            expected_version=picking.version,
        )
    StockReservationAllocation.objects.filter(pk=released_context.allocation.pk).service_update(
        status=StockReservationAllocation.Status.ACTIVE
    )
    completed = complete_picking(
        picking_list_id=picking.pk,
        actor=inventory_actor,
        expected_version=picking.version,
    ).picking_list
    assert complete_picking(
        picking_list_id=completed.pk,
        actor=inventory_actor,
        expected_version=1,
    ).already_applied

    with pytest.raises(FulfillmentTransitionError, match="discrepancia abierta"):
        reopen_picking_after_discrepancy(
            picking_list_id=completed.pk,
            actor=inventory_actor,
            expected_version=completed.version,
            reason="No corresponde",
        )
    PickingList.objects.filter(pk=completed.pk).service_update(
        status=PickingList.Status.DISCREPANCY
    )
    with pytest.raises(ValidationError, match="motivo"):
        reopen_picking_after_discrepancy(
            picking_list_id=completed.pk,
            actor=inventory_actor,
            expected_version=completed.version,
            reason=" ",
        )


def test_verify_covers_separation_active_quantity_quality_and_idempotency(
    released_context,
    inventory_actor,
    edge_verifier,
):
    _to_picked(released_context, inventory_actor)
    with pytest.raises(PermissionDenied, match="distinto"):
        verify_picking(
            picking_list_id=released_context.picking.pk,
            actor=inventory_actor,
            expected_version=released_context.picking.version,
        )

    StockReservationAllocation.objects.filter(pk=released_context.allocation.pk).service_update(
        status=StockReservationAllocation.Status.RELEASED
    )
    with pytest.raises(FulfillmentTransitionError, match="reserva activa"):
        verify_picking(
            picking_list_id=released_context.picking.pk,
            actor=edge_verifier,
            expected_version=released_context.picking.version,
        )
    StockReservationAllocation.objects.filter(pk=released_context.allocation.pk).service_update(
        status=StockReservationAllocation.Status.ACTIVE
    )
    PickingLine.objects.filter(pk=released_context.line.pk).service_update(
        picked_quantity=Decimal("0")
    )
    with pytest.raises(FulfillmentTransitionError, match="sin cantidad"):
        verify_picking(
            picking_list_id=released_context.picking.pk,
            actor=edge_verifier,
            expected_version=released_context.picking.version,
        )
    PickingLine.objects.filter(pk=released_context.line.pk).service_update(
        picked_quantity=Decimal("5"),
        quality_status=QualityStatus.QUARANTINE,
    )
    with pytest.raises(FulfillmentTransitionError, match="calidad"):
        verify_picking(
            picking_list_id=released_context.picking.pk,
            actor=edge_verifier,
            expected_version=released_context.picking.version,
        )
    PickingLine.objects.filter(pk=released_context.line.pk).service_update(
        quality_status=QualityStatus.RELEASED
    )
    verified = verify_picking(
        picking_list_id=released_context.picking.pk,
        actor=edge_verifier,
        expected_version=released_context.picking.version,
    ).picking_list
    assert verify_picking(
        picking_list_id=verified.pk,
        actor=edge_verifier,
        expected_version=1,
    ).already_applied


@pytest.mark.parametrize(
    ("product_fixture", "identity_fixture", "identity_field", "expected"),
    (
        ("batch_product", "active_batch", "batch", "lote vencido o inactivo"),
        ("serial_product", "active_serial", "serial_number", "serie inactiva"),
    ),
)
def test_verify_rejects_inactive_tracked_identity(
    request,
    django_user_model,
    inventory_actor,
    inventory_warehouse,
    inventory_location,
    order_request_factory,
    product_fixture,
    identity_fixture,
    identity_field,
    expected,
):
    product = request.getfixturevalue(product_fixture)
    identity = request.getfixturevalue(identity_fixture)
    context = _release(
        _build_reserved(
            actor=inventory_actor,
            order_request_factory=order_request_factory,
            product=product,
            warehouse=inventory_warehouse,
            location=inventory_location,
            requested=Decimal("1"),
            physical=Decimal("1"),
            **{identity_field: identity},
        ),
        inventory_actor,
    )
    _to_picked(context, inventory_actor)
    verifier = django_user_model.objects.create_superuser(
        username=f"edge-{identity_field}-verifier",
        email=f"edge-{identity_field}-verifier@example.invalid",
        password="TestPass!2468",
    )
    _raw_update(identity, is_active=False)

    with pytest.raises(FulfillmentTransitionError, match=expected):
        verify_picking(
            picking_list_id=context.picking.pk,
            actor=verifier,
            expected_version=context.picking.version,
        )


def test_create_package_rejects_state_warehouse_type_and_stale_version(
    released_context,
    inventory_actor,
    edge_verifier,
    inventory_warehouse,
    second_inventory_warehouse,
):
    with pytest.raises(FulfillmentTransitionError, match="no est"):
        create_package(
            fulfillment_order_id=released_context.fulfillment.pk,
            origin_warehouse_id=inventory_warehouse.pk,
            package_type=Package.PackageType.BOX,
            actor=inventory_actor,
            expected_version=released_context.fulfillment.version,
        )
    _to_verified(released_context, inventory_actor, edge_verifier)

    with pytest.raises(FulfillmentConcurrencyError, match="versi"):
        create_package(
            fulfillment_order_id=released_context.fulfillment.pk,
            origin_warehouse_id=inventory_warehouse.pk,
            package_type=Package.PackageType.BOX,
            actor=inventory_actor,
            expected_version=released_context.fulfillment.version + 1,
        )
    with pytest.raises(FulfillmentTransitionError, match="No existe picking"):
        create_package(
            fulfillment_order_id=released_context.fulfillment.pk,
            origin_warehouse_id=second_inventory_warehouse.pk,
            package_type=Package.PackageType.BOX,
            actor=inventory_actor,
            expected_version=released_context.fulfillment.version,
        )
    with pytest.raises(ValidationError, match="tipo"):
        create_package(
            fulfillment_order_id=released_context.fulfillment.pk,
            origin_warehouse_id=inventory_warehouse.pk,
            package_type="INVALID",
            actor=inventory_actor,
            expected_version=released_context.fulfillment.version,
        )


def test_package_item_seal_reopen_and_remove_error_and_idempotent_paths(
    released_context,
    inventory_actor,
    edge_verifier,
    inventory_warehouse,
    second_inventory_warehouse,
):
    _to_verified(released_context, inventory_actor, edge_verifier)
    package = _create_open_package(released_context, inventory_actor, inventory_warehouse)
    with pytest.raises(FulfillmentConcurrencyError, match="versi"):
        add_picking_line_to_package(
            package_id=package.pk,
            picking_line_id=released_context.line.pk,
            quantity=Decimal("1"),
            actor=inventory_actor,
            expected_version=package.version + 1,
        )
    PickingList.objects.filter(pk=released_context.picking.pk).service_update(
        status=PickingList.Status.PICKED
    )
    with pytest.raises(FulfillmentTransitionError, match="verificada"):
        add_picking_line_to_package(
            package_id=package.pk,
            picking_line_id=released_context.line.pk,
            quantity=Decimal("1"),
            actor=inventory_actor,
            expected_version=package.version,
        )
    PickingList.objects.filter(pk=released_context.picking.pk).service_update(
        status=PickingList.Status.VERIFIED
    )
    PickingLine.objects.filter(pk=released_context.line.pk).service_update(
        warehouse_id=second_inventory_warehouse.pk
    )
    with pytest.raises(ValidationError, match="otro almac"):
        add_picking_line_to_package(
            package_id=package.pk,
            picking_line_id=released_context.line.pk,
            quantity=Decimal("1"),
            actor=inventory_actor,
            expected_version=package.version,
        )
    PickingLine.objects.filter(pk=released_context.line.pk).service_update(
        warehouse_id=inventory_warehouse.pk
    )
    for quantity, expected in ((Decimal("0"), "positiva"), (Decimal("6"), "supera")):
        with pytest.raises(ValidationError, match=expected):
            add_picking_line_to_package(
                package_id=package.pk,
                picking_line_id=released_context.line.pk,
                quantity=quantity,
                actor=inventory_actor,
                expected_version=package.version,
            )
    package = add_picking_line_to_package(
        package_id=package.pk,
        picking_line_id=released_context.line.pk,
        quantity=Decimal("5"),
        actor=inventory_actor,
        expected_version=package.version,
    ).package
    item = package.items.get()
    package = seal_package(
        package_id=package.pk,
        actor=inventory_actor,
        expected_version=package.version,
    ).package
    assert seal_package(
        package_id=package.pk,
        actor=inventory_actor,
        expected_version=1,
    ).already_applied
    with pytest.raises(FulfillmentTransitionError, match="abierto"):
        add_picking_line_to_package(
            package_id=package.pk,
            picking_line_id=released_context.line.pk,
            quantity=Decimal("1"),
            actor=inventory_actor,
            expected_version=package.version,
        )
    with pytest.raises(FulfillmentTransitionError, match="abierto"):
        remove_package_item(
            package_item_id=item.pk,
            actor=inventory_actor,
            expected_version=package.version,
        )
    with pytest.raises(ValidationError, match="motivo"):
        reopen_package(
            package_id=package.pk,
            actor=inventory_actor,
            expected_version=package.version,
            reason=" ",
        )
    package = reopen_package(
        package_id=package.pk,
        actor=inventory_actor,
        expected_version=package.version,
        reason="Control de borde",
    ).package
    package = remove_package_item(
        package_item_id=item.pk,
        actor=inventory_actor,
        expected_version=package.version,
    ).package
    with pytest.raises(PackageItem.DoesNotExist):
        remove_package_item(
            package_item_id=999_999_999,
            actor=inventory_actor,
            expected_version=package.version,
        )
    with pytest.raises(FulfillmentTransitionError, match="vac"):
        seal_package(
            package_id=package.pk,
            actor=inventory_actor,
            expected_version=package.version,
        )


def test_complete_packing_rejects_missing_open_and_incomplete_packages_then_is_idempotent(
    released_context,
    inventory_actor,
    edge_verifier,
    inventory_warehouse,
):
    _to_verified(released_context, inventory_actor, edge_verifier)
    with pytest.raises(FulfillmentTransitionError, match="sellados"):
        complete_packing(
            fulfillment_order_id=released_context.fulfillment.pk,
            actor=inventory_actor,
            expected_version=released_context.fulfillment.version,
        )
    package = _create_open_package(released_context, inventory_actor, inventory_warehouse)
    released_context.fulfillment.refresh_from_db()
    with pytest.raises(FulfillmentTransitionError, match="sellados"):
        complete_packing(
            fulfillment_order_id=released_context.fulfillment.pk,
            actor=inventory_actor,
            expected_version=released_context.fulfillment.version,
        )
    package = add_picking_line_to_package(
        package_id=package.pk,
        picking_line_id=released_context.line.pk,
        quantity=Decimal("2"),
        actor=inventory_actor,
        expected_version=package.version,
    ).package
    package = seal_package(
        package_id=package.pk,
        actor=inventory_actor,
        expected_version=package.version,
    ).package
    released_context.fulfillment.refresh_from_db()
    with pytest.raises(FulfillmentTransitionError, match="cantidad verificada"):
        complete_packing(
            fulfillment_order_id=released_context.fulfillment.pk,
            actor=inventory_actor,
            expected_version=released_context.fulfillment.version,
        )
    package = reopen_package(
        package_id=package.pk,
        actor=inventory_actor,
        expected_version=package.version,
        reason="Completar contenido",
    ).package
    package = add_picking_line_to_package(
        package_id=package.pk,
        picking_line_id=released_context.line.pk,
        quantity=Decimal("3"),
        actor=inventory_actor,
        expected_version=package.version,
    ).package
    seal_package(
        package_id=package.pk,
        actor=inventory_actor,
        expected_version=package.version,
    )
    released_context.fulfillment.refresh_from_db()
    packed = complete_packing(
        fulfillment_order_id=released_context.fulfillment.pk,
        actor=inventory_actor,
        expected_version=released_context.fulfillment.version,
    ).fulfillment_order
    assert complete_packing(
        fulfillment_order_id=packed.pk,
        actor=inventory_actor,
        expected_version=1,
    ).already_applied


def test_terminal_fulfillment_blocks_new_wave_and_package_mutation(
    released_context,
    inventory_actor,
    edge_verifier,
    inventory_warehouse,
):
    _to_verified(released_context, inventory_actor, edge_verifier)
    package = _create_open_package(released_context, inventory_actor, inventory_warehouse)
    FulfillmentOrder.objects.filter(pk=released_context.fulfillment.pk).service_update(
        status=FulfillmentOrder.Status.CANCELLED
    )

    with pytest.raises(FulfillmentTransitionError, match="terminal"):
        create_picking_wave_for_unassigned_allocations(
            fulfillment_order=released_context.fulfillment.pk,
            actor=inventory_actor,
        )
    with pytest.raises(FulfillmentTransitionError, match="terminal"):
        add_picking_line_to_package(
            package_id=package.pk,
            picking_line_id=released_context.line.pk,
            quantity=Decimal("1"),
            actor=inventory_actor,
            expected_version=package.version,
        )
