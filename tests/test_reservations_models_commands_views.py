from datetime import timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import ReservationAuditEvent
from apps.inventory.models import StockBalance, StockMovement, StockMovementLine
from apps.inventory.services import post_stock_movement
from apps.orders.models import CommercialRequest
from apps.orders.services import (
    approve_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
)
from apps.reservations.admin import ReadOnlyReservationAdmin
from apps.reservations.models import (
    ReservationLedgerEntry,
    StockReservation,
    StockReservationAllocation,
)
from apps.reservations.services import create_stock_reservation, release_stock_reservation
from apps.traceability.models import Batch, QualityStatus, SerialNumber
from apps.warehouses.models import Warehouse

pytestmark = pytest.mark.django_db


def approved_request(factory, users, *, quantity=Decimal("2")):
    request = factory(quantity=quantity)
    submit_commercial_request(request_id=request.pk, actor=users["advisor"], expected_version=1)
    start_commercial_request_review(
        request_id=request.pk, actor=users["operator"], expected_version=2
    )
    return approve_commercial_request(
        request_id=request.pk, actor=users["operator"], expected_version=3
    ).request


def reservation_setup(factory, users, product, warehouse, *, expires_at=None):
    warehouse.allows_commercial_reservations = True
    warehouse.save(update_fields=("allows_commercial_reservations",))
    movement = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.RECEIPT,
        created_by=users["admin"],
        updated_by=users["admin"],
    )
    StockMovementLine.objects.create(
        movement=movement,
        line_number=1,
        product=product,
        destination_warehouse=warehouse,
        destination_quality_status=QualityStatus.RELEASED,
        quantity=Decimal("5"),
    )
    post_stock_movement(movement, users["admin"])
    request = approved_request(factory, users)
    return create_stock_reservation(
        commercial_request_id=request.pk,
        actor=users["warehouse_operator"],
        expected_request_version=request.version,
        expires_at=expires_at,
    ).reservation


def test_models_are_immutable_and_identifiers_derive_from_pk(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    reservation = reservation_setup(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    assert reservation.reservation_number == f"RSV-{reservation.pk:08d}"
    line = reservation.lines.get()
    allocation = line.allocations.get()
    entry = reservation.ledger_entries.get()
    with pytest.raises(ValidationError, match="servicios"):
        StockReservation.objects.filter(pk=reservation.pk).update(version=99)
    with pytest.raises(ValidationError, match="eliminarse"):
        line.delete()
    with pytest.raises(ValidationError, match="servicios"):
        allocation.quantity = Decimal("1")
        allocation.save()
    with pytest.raises(ValidationError, match="inmutable"):
        ReservationLedgerEntry.objects.filter(pk=entry.pk).delete()


def test_warehouse_reservation_rules_and_priority_validation(inventory_warehouse):
    inventory_warehouse.warehouse_kind = Warehouse.WarehouseKind.QUARANTINE
    inventory_warehouse.allows_commercial_reservations = True
    with pytest.raises(ValidationError, match="no admite"):
        inventory_warehouse.full_clean()
    inventory_warehouse.allows_commercial_reservations = False
    inventory_warehouse.reservation_priority = -1
    with pytest.raises(ValidationError):
        inventory_warehouse.full_clean()


def test_integrity_and_expiry_commands_are_read_only_by_default(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    reservation = reservation_setup(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    call_command("verify_reservation_integrity", stdout=StringIO())
    call_command("verify_inventory_integrity", stdout=StringIO())
    StockReservation.objects.filter(pk=reservation.pk).service_update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    output = StringIO()
    call_command("process_expired_reservations", stdout=output)
    reservation.refresh_from_db()
    assert reservation.status == StockReservation.Status.RESERVED
    assert "solo lectura" in output.getvalue()
    call_command(
        "process_expired_reservations",
        "--request",
        str(reservation.commercial_request_id),
        stdout=StringIO(),
    )
    with pytest.raises(CommandError, match="--actor"):
        call_command("process_expired_reservations", "--apply")
    with pytest.raises(CommandError, match="no existe"):
        call_command(
            "process_expired_reservations",
            "--apply",
            "--actor",
            "NO-EXISTE",
        )
    with pytest.raises(CommandError, match="no tiene permiso"):
        call_command(
            "process_expired_reservations",
            "--apply",
            "--actor",
            order_users["advisor"].username,
        )


def test_reservation_admin_is_strictly_read_only():
    model_admin = ReadOnlyReservationAdmin(StockReservation, admin.site)
    assert not model_admin.has_add_permission(None)
    assert not model_admin.has_change_permission(None)
    assert not model_admin.has_delete_permission(None)


def test_expiry_apply_releases_with_authorized_actor(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    reservation = reservation_setup(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    StockReservation.objects.filter(pk=reservation.pk).service_update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    call_command(
        "process_expired_reservations",
        "--apply",
        "--actor",
        order_users["warehouse_manager"].username,
        "--reservation",
        str(reservation.pk),
        stdout=StringIO(),
    )
    reservation.refresh_from_db()
    assert reservation.status == StockReservation.Status.EXPIRED
    assert not StockReservationAllocation.objects.filter(
        reservation_line__reservation=reservation,
        status=StockReservationAllocation.Status.ACTIVE,
    ).exists()
    assert ReservationAuditEvent.objects.filter(
        reservation=reservation,
        event_type=ReservationAuditEvent.EventType.RESERVATION_EXPIRED,
    ).exists()


def test_reservation_routes_permissions_and_post_only_actions(
    client,
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    reservation = reservation_setup(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    assert client.get(reverse("reservations:list")).status_code == 302
    client.force_login(order_users["advisor"])
    assert client.get(reverse("reservations:detail", args=(reservation.pk,))).status_code == 200
    assert client.get(reverse("reservations:top-up", args=(reservation.pk,))).status_code == 403
    client.force_login(order_users["warehouse_operator"])
    assert client.get(reverse("reservations:list")).status_code == 200
    assert client.get(reverse("reservations:top-up", args=(reservation.pk,))).status_code == 404
    assert client.get(reverse("reservations:release", args=(reservation.pk,))).status_code == 403
    client.force_login(order_users["warehouse_manager"])
    assert client.get(reverse("audit:reservation-list")).status_code == 200
    assert client.get(reverse("reservations:release", args=(reservation.pk,))).status_code == 404


def test_advisor_cannot_see_another_advisors_reservation(
    client,
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    reservation = reservation_setup(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    client.force_login(order_users["other_advisor"])
    assert client.get(reverse("reservations:detail", args=(reservation.pk,))).status_code == 404


def test_pending_preview_list_filters_and_audit_filters(
    client,
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    reservation = reservation_setup(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    client.force_login(order_users["warehouse_manager"])
    response = client.get(
        reverse("reservations:list"),
        {"status": reservation.status, "q": "Cliente de Prueba"},
    )
    assert response.status_code == 200
    assert list(response.context["reservations"]) == [reservation]
    assert client.get(reverse("reservations:pending")).status_code == 200
    preview_url = reverse("reservations:preview", args=(reservation.commercial_request_id,))
    assert client.get(preview_url).status_code == 200
    preview = client.get(preview_url, {"allow_cross_warehouse": "on"})
    assert preview.status_code == 200
    assert preview.context["preview"].lines[0].shortage_quantity == 0
    audit = client.get(
        reverse("audit:reservation-list"),
        {
            "event_type": ReservationAuditEvent.EventType.RESERVATION_PREVIEWED,
            "actor": order_users["warehouse_manager"].username,
            "reservation": reservation.reservation_number,
            "request_number": reservation.commercial_request.request_number,
            "customer": "Cliente de Prueba",
            "status": reservation.status,
            "date_from": timezone.localdate().isoformat(),
            "date_to": timezone.localdate().isoformat(),
        },
    )
    assert audit.status_code == 200


def test_create_release_and_invalid_mutation_forms_through_views(
    client,
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    reservation = reservation_setup(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    release_stock_reservation(
        reservation_id=reservation.pk,
        actor=order_users["warehouse_manager"],
        expected_version=reservation.version,
        reason="Preparar segunda reserva",
    )
    client.force_login(order_users["warehouse_manager"])
    create_url = reverse("reservations:create", args=(reservation.commercial_request_id,))
    assert client.get(create_url).status_code == 200
    invalid = client.post(
        create_url,
        {
            "preferred_warehouse": "",
            "expected_request_version": reservation.commercial_request.version,
        },
    )
    assert invalid.status_code == 200
    response = client.post(
        create_url,
        {
            "preferred_warehouse": "",
            "allow_cross_warehouse": "on",
            "expected_request_version": reservation.commercial_request.version,
        },
    )
    assert response.status_code == 302
    recreated = StockReservation.objects.get(
        commercial_request=reservation.commercial_request,
        status=StockReservation.Status.RESERVED,
    )
    release_url = reverse("reservations:release", args=(recreated.pk,))
    with pytest.raises(ValidationError):
        client.post(release_url, {"expected_version": recreated.version})
    response = client.post(
        release_url,
        {"expected_version": recreated.version, "reason": "Liberación desde interfaz"},
    )
    assert response.status_code == 302


def test_partial_top_up_view_and_invalid_top_up_form(
    client,
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    inventory_warehouse.allows_commercial_reservations = True
    inventory_warehouse.save(update_fields=("allows_commercial_reservations",))
    movement = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.RECEIPT,
        created_by=order_users["admin"],
        updated_by=order_users["admin"],
    )
    StockMovementLine.objects.create(
        movement=movement,
        line_number=1,
        product=inventory_product,
        destination_warehouse=inventory_warehouse,
        quantity=Decimal("2"),
    )
    post_stock_movement(movement, order_users["admin"])
    request = approved_request(order_request_factory, order_users, quantity=Decimal("5"))
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
        allow_partial=True,
    ).reservation
    balance = reservation.lines.get().allocations.get().stock_balance
    StockBalance = balance.__class__
    StockBalance.objects.filter(pk=balance.pk).update(physical_quantity=Decimal("5"))
    client.force_login(order_users["warehouse_operator"])
    top_up_url = reverse("reservations:top-up", args=(reservation.pk,))
    with pytest.raises(ValidationError):
        client.post(top_up_url, {})
    response = client.post(top_up_url, {"expected_version": reservation.version})
    assert response.status_code == 302
    reservation.refresh_from_db()
    assert reservation.status == StockReservation.Status.RESERVED


def test_integrity_command_filters_and_rejects_unknown_scope(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    reservation = reservation_setup(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    for args in (
        ("--reservation", str(reservation.pk)),
        ("--request", str(reservation.commercial_request_id)),
        ("--product", inventory_product.code),
        ("--warehouse", inventory_warehouse.code),
    ):
        call_command("verify_reservation_integrity", *args, stdout=StringIO())
    with pytest.raises(CommandError, match="producto"):
        call_command("verify_reservation_integrity", "--product", "NO-EXISTE")
    with pytest.raises(CommandError, match="almacén"):
        call_command("verify_reservation_integrity", "--warehouse", "NO-EXISTE")


def test_integrity_command_reports_corrupted_projection_and_status(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    reservation = reservation_setup(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    allocation = reservation.lines.get().allocations.get()
    balance = allocation.stock_balance
    balance.__class__.objects.filter(pk=balance.pk).update(reserved_quantity=Decimal("1"))
    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_reservation_integrity")
    balance.__class__.objects.filter(pk=balance.pk).update(reserved_quantity=Decimal("2"))
    StockReservation.objects.filter(pk=reservation.pk).service_update(
        status=StockReservation.Status.PARTIALLY_RESERVED
    )
    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_reservation_integrity")


def test_integrity_command_detects_invalid_dimensions_signs_and_capacity(
    order_request_factory,
    order_users,
    inventory_product,
    batch_product,
    inventory_warehouse,
    second_inventory_warehouse,
):
    reservation = reservation_setup(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    allocation = reservation.lines.get().allocations.get()
    StockReservationAllocation.objects.filter(pk=allocation.pk).service_update(
        product_id=batch_product.pk,
        warehouse_id=second_inventory_warehouse.pk,
        quality_status=QualityStatus.QUARANTINE,
    )
    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_reservation_integrity", stderr=StringIO())

    entry = reservation.ledger_entries.get()
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE reservations_reservationledgerentry SET quantity_delta = %s WHERE id = %s",
            [Decimal("-2"), entry.pk],
        )
    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_reservation_integrity", stderr=StringIO())

    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE reservations_reservationledgerentry "
            "SET event_type = %s, quantity_delta = %s WHERE id = %s",
            [ReservationLedgerEntry.EventType.RELEASED, Decimal("2"), entry.pk],
        )
    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_reservation_integrity", stderr=StringIO())


def test_integrity_command_detects_lifecycle_corruption_and_warns_expiry(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    reservation = reservation_setup(
        order_request_factory,
        order_users,
        inventory_product,
        inventory_warehouse,
    )
    StockReservation.objects.filter(pk=reservation.pk).service_update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    request = reservation.commercial_request
    request.status = CommercialRequest.Status.CANCELLED
    request.cancelled_at = timezone.now()
    request.cancelled_by = order_users["operator"]
    request._workflow_write = True
    request._service_write = True
    request.save(update_fields=("status", "cancelled_at", "cancelled_by", "updated_at"))
    stderr = StringIO()
    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_reservation_integrity", stderr=stderr)
    assert "vencida y pendiente" in stderr.getvalue()

    request.status = CommercialRequest.Status.APPROVED
    request._workflow_write = True
    request._service_write = True
    request.save(update_fields=("status", "updated_at"))
    StockReservation.objects.filter(pk=reservation.pk).service_update(
        status=StockReservation.Status.RELEASED
    )
    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_reservation_integrity", stderr=StringIO())

    StockReservation.objects.filter(pk=reservation.pk).service_update(
        status=StockReservation.Status.RESERVED
    )
    StockReservationAllocation.objects.filter(
        reservation_line__reservation=reservation
    ).service_update(status=StockReservationAllocation.Status.RELEASED)
    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_reservation_integrity", stderr=StringIO())


def test_integrity_command_detects_inactive_batch_and_serial(
    order_request_factory,
    order_users,
    batch_product,
    serial_product,
    inventory_warehouse,
):
    inventory_warehouse.allows_commercial_reservations = True
    inventory_warehouse.save(update_fields=("allows_commercial_reservations",))
    batch = Batch.objects.create(
        product=batch_product,
        code="INTEGRITY-BATCH",
        expiry_date=timezone.localdate() + timedelta(days=30),
    )
    StockBalance.objects.create(
        product=batch_product,
        warehouse=inventory_warehouse,
        batch=batch,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("2"),
    )
    batch_request = approved_request(
        lambda **kwargs: order_request_factory(product=batch_product, **kwargs),
        order_users,
    )
    create_stock_reservation(
        commercial_request_id=batch_request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=batch_request.version,
    )

    serial = SerialNumber.objects.create(
        product=serial_product,
        serial_number="INTEGRITY-SERIAL",
    )
    StockBalance.objects.create(
        product=serial_product,
        warehouse=inventory_warehouse,
        serial_number=serial,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("1"),
    )
    serial_request = approved_request(
        lambda **kwargs: order_request_factory(product=serial_product, **kwargs),
        order_users,
        quantity=Decimal("1"),
    )
    create_stock_reservation(
        commercial_request_id=serial_request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=serial_request.version,
    )
    Batch.objects.filter(pk=batch.pk).update(is_active=False)
    SerialNumber.objects.filter(pk=serial.pk).update(is_active=False)
    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_reservation_integrity", stderr=StringIO())
