from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import DecimalField, Value
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from apps.inventory.availability import commercially_allocatable_balances
from apps.inventory.models import StockBalance
from apps.orders.services import (
    approve_commercial_request,
    cancel_commercial_request,
    get_commercial_request_availability,
    start_commercial_request_review,
    submit_commercial_request,
)
from apps.reservations.models import (
    ReservationLedgerEntry,
    StockReservation,
    StockReservationAllocation,
    StockReservationAllocationQuerySet,
)
from apps.reservations.policies import visible_stock_reservations
from apps.reservations.services import (
    create_stock_reservation,
    preview_stock_reservation,
    release_stock_reservation,
    top_up_stock_reservation,
)
from apps.traceability.models import QualityStatus
from apps.warehouses.models import Warehouse, WarehouseLocation, WarehouseUserAccess
from apps.warehouses.services import update_warehouse_user_access

pytestmark = pytest.mark.django_db(transaction=True)


def _eligible(warehouse):
    warehouse.allows_commercial_reservations = True
    warehouse.save(update_fields=("allows_commercial_reservations",))
    return warehouse


def _approve_as_admin(request, actor):
    submit_commercial_request(request_id=request.pk, actor=actor, expected_version=request.version)
    start_commercial_request_review(request_id=request.pk, actor=actor, expected_version=2)
    return approve_commercial_request(
        request_id=request.pk, actor=actor, expected_version=3
    ).request


def test_shared_commercial_availability_filters_dimensions_and_lock_mode(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    inventory_location,
):
    warehouse = _eligible(inventory_warehouse)
    valid = StockBalance.objects.create(
        product=inventory_product,
        warehouse=warehouse,
        location=inventory_location,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("5"),
        reserved_quantity=Decimal("2"),
    )
    inactive_location = WarehouseLocation.objects.create(
        warehouse=warehouse, code="INACTIVE", name="Inactiva", is_active=False
    )
    StockBalance.objects.create(
        product=inventory_product,
        warehouse=warehouse,
        location=inactive_location,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("4"),
    )
    not_reservable = Warehouse.objects.create(
        code="NO-RES", name="No reservable", warehouse_kind=Warehouse.WarehouseKind.GENERAL
    )
    StockBalance.objects.create(
        product=inventory_product,
        warehouse=not_reservable,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("4"),
    )
    quarantine = Warehouse.objects.create(
        code="QUA-RES",
        name="Cuarentena",
        warehouse_kind=Warehouse.WarehouseKind.QUARANTINE,
        allows_commercial_reservations=True,
    )
    StockBalance.objects.create(
        product=inventory_product,
        warehouse=quarantine,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("4"),
    )
    before = list(
        StockBalance.objects.order_by("pk").values_list(
            "pk", "physical_quantity", "reserved_quantity", "blocked_quantity"
        )
    )

    assert list(commercially_allocatable_balances(product_ids=[inventory_product.pk])) == [valid]
    assert valid.allocatable_quantity == Decimal("3")
    assert before == list(
        StockBalance.objects.order_by("pk").values_list(
            "pk", "physical_quantity", "reserved_quantity", "blocked_quantity"
        )
    )
    with pytest.raises(TransactionManagementError):
        commercially_allocatable_balances(product_ids=[inventory_product.pk], lock=True)
    with transaction.atomic():
        assert list(
            commercially_allocatable_balances(
                product_ids=[inventory_product.pk], actor=inventory_actor, lock=True
            )
        ) == [valid]


def test_order_report_and_reservation_preview_share_the_same_projection(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    warehouse = _eligible(inventory_warehouse)
    StockBalance.objects.create(
        product=inventory_product,
        warehouse=warehouse,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("8"),
        reserved_quantity=Decimal("2"),
    )
    request = _approve_as_admin(
        order_request_factory(
            actor=inventory_actor,
            advisor=inventory_actor,
            quantity=Decimal("7"),
        ),
        inventory_actor,
    )

    report = get_commercial_request_availability(request_id=request.pk, actor=inventory_actor)
    preview = preview_stock_reservation(
        commercial_request=request,
        actor=inventory_actor,
        allow_partial=True,
    )

    assert report.lines[0].allocatable_quantity == Decimal("6")
    assert preview.lines[0].proposed_quantity == report.lines[0].allocatable_quantity
    assert preview.lines[0].shortage_quantity == report.lines[0].shortage_quantity


def test_consumption_properties_keep_original_quantity_and_cover_dispatched_stock(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    warehouse = _eligible(inventory_warehouse)
    StockBalance.objects.create(
        product=inventory_product,
        warehouse=warehouse,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("5"),
    )
    request = _approve_as_admin(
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
    ).reservation
    line = reservation.lines.get()
    allocation = line.allocations.get()
    allocation.status = StockReservationAllocation.Status.PARTIALLY_CONSUMED
    allocation._consumed_quantity = Decimal("2")
    line._prefetched_objects_cache = {"allocations": [allocation]}

    assert allocation.quantity == Decimal("5")
    assert allocation.active_quantity == Decimal("3")
    assert allocation.consumed_quantity == Decimal("2")
    assert allocation.terminal_quantity == 0
    assert allocation.is_active_for_consumption
    assert line.active_reserved_quantity == Decimal("3")
    assert line.consumed_quantity == Decimal("2")
    assert line.covered_quantity == Decimal("5")
    assert line.shortage_quantity == 0


def test_release_after_partial_consumption_only_releases_the_active_remainder(
    monkeypatch,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    warehouse = _eligible(inventory_warehouse)
    balance = StockBalance.objects.create(
        product=inventory_product,
        warehouse=warehouse,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("5"),
    )
    request = _approve_as_admin(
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
    ).reservation
    allocation = reservation.lines.get().allocations.get()
    consumed_ledger = ReservationLedgerEntry(
        effective_at=timezone.now(),
        reservation=reservation,
        reservation_line=allocation.reservation_line,
        allocation=allocation,
        stock_balance=balance,
        event_type=ReservationLedgerEntry.EventType.CONSUMED,
        quantity_delta=Decimal("-2"),
        reserved_balance_after=Decimal("3"),
        actor=inventory_actor,
    )
    consumed_ledger._reservation_service_write = True
    consumed_ledger.full_clean()
    consumed_ledger.save(force_insert=True)
    StockBalance.objects.filter(pk=balance.pk).update(reserved_quantity=Decimal("3"))
    StockReservationAllocation.objects.filter(pk=allocation.pk).service_update(
        status=StockReservationAllocation.Status.PARTIALLY_CONSUMED
    )

    def annotate_consumed(queryset):
        return queryset.annotate(
            _consumed_quantity=Value(
                Decimal("2"), output_field=DecimalField(max_digits=20, decimal_places=6)
            )
        )

    monkeypatch.setattr(
        StockReservationAllocationQuerySet,
        "with_consumed_quantity",
        annotate_consumed,
    )
    result = release_stock_reservation(
        reservation_id=reservation.pk,
        actor=inventory_actor,
        expected_version=reservation.version,
        reason="Liberación del remanente",
    )

    balance.refresh_from_db()
    allocation.refresh_from_db()
    assert result.reservation.status == result.reservation.Status.RELEASED
    assert allocation.quantity == Decimal("5")
    assert allocation.status == allocation.Status.RELEASED
    assert balance.reserved_quantity == 0
    assert ReservationLedgerEntry.objects.get(
        allocation=allocation, event_type=ReservationLedgerEntry.EventType.RELEASED
    ).quantity_delta == Decimal("-3")


def test_operational_reservation_visibility_is_scoped_by_warehouse(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    StockBalance.objects.create(
        product=inventory_product,
        warehouse=inventory_warehouse,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("2"),
    )
    unassigned = Warehouse.objects.create(
        code="UNASSIGNED",
        name="Sin asignación",
        warehouse_kind=Warehouse.WarehouseKind.GENERAL,
        allows_commercial_reservations=True,
    )
    StockBalance.objects.create(
        product=inventory_product,
        warehouse=unassigned,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("2"),
    )
    assigned_request = _approve_as_admin(
        order_request_factory(quantity=Decimal("2")), order_users["admin"]
    )
    assigned_reservation = create_stock_reservation(
        commercial_request_id=assigned_request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=assigned_request.version,
        preferred_warehouse_id=inventory_warehouse.pk,
        allow_cross_warehouse=False,
    ).reservation
    unassigned_request = _approve_as_admin(
        order_request_factory(quantity=Decimal("2")), order_users["admin"]
    )
    unassigned_reservation = create_stock_reservation(
        commercial_request_id=unassigned_request.pk,
        actor=order_users["admin"],
        expected_request_version=unassigned_request.version,
        preferred_warehouse_id=unassigned.pk,
        allow_cross_warehouse=False,
    ).reservation

    for role in ("warehouse_operator", "warehouse_manager", "quality"):
        visible_ids = set(
            visible_stock_reservations(order_users[role]).values_list("pk", flat=True)
        )
        assert visible_ids == {assigned_reservation.pk}
    assert set(visible_stock_reservations(order_users["auditor"]).values_list("pk", flat=True)) == {
        assigned_reservation.pk,
        unassigned_reservation.pk,
    }


def test_reservation_mutations_enforce_operate_and_manage_access(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    balance = StockBalance.objects.create(
        product=inventory_product,
        warehouse=inventory_warehouse,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("2"),
    )
    request = _approve_as_admin(order_request_factory(quantity=Decimal("4")), order_users["admin"])
    operator_access = WarehouseUserAccess.objects.get(
        user=order_users["warehouse_operator"], warehouse=inventory_warehouse
    )
    operator_access = update_warehouse_user_access(
        actor=order_users["admin"],
        access_id=operator_access.pk,
        access_level=WarehouseUserAccess.AccessLevel.VIEW,
        expected_version=operator_access.version,
    )
    with pytest.raises(PermissionDenied, match="acceso"):
        create_stock_reservation(
            commercial_request_id=request.pk,
            actor=order_users["warehouse_operator"],
            expected_request_version=request.version,
            preferred_warehouse_id=inventory_warehouse.pk,
            allow_cross_warehouse=False,
            allow_partial=True,
        )
    balance.refresh_from_db()
    assert balance.reserved_quantity == 0

    operator_access = update_warehouse_user_access(
        actor=order_users["admin"],
        access_id=operator_access.pk,
        access_level=WarehouseUserAccess.AccessLevel.OPERATE,
        expected_version=operator_access.version,
    )
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
        preferred_warehouse_id=inventory_warehouse.pk,
        allow_cross_warehouse=False,
        allow_partial=True,
    ).reservation
    assert reservation.status == StockReservation.Status.PARTIALLY_RESERVED

    operator_access = update_warehouse_user_access(
        actor=order_users["admin"],
        access_id=operator_access.pk,
        access_level=WarehouseUserAccess.AccessLevel.VIEW,
        expected_version=operator_access.version,
    )
    with pytest.raises(PermissionDenied, match="acceso"):
        top_up_stock_reservation(
            reservation_id=reservation.pk,
            actor=order_users["warehouse_operator"],
            expected_version=reservation.version,
        )

    manager_access = WarehouseUserAccess.objects.get(
        user=order_users["warehouse_manager"], warehouse=inventory_warehouse
    )
    manager_access = update_warehouse_user_access(
        actor=order_users["admin"],
        access_id=manager_access.pk,
        access_level=WarehouseUserAccess.AccessLevel.OPERATE,
        expected_version=manager_access.version,
    )
    with pytest.raises(PermissionDenied, match="acceso"):
        release_stock_reservation(
            reservation_id=reservation.pk,
            actor=order_users["warehouse_manager"],
            expected_version=reservation.version,
            reason="Prueba de acceso insuficiente",
        )
    manager_access = update_warehouse_user_access(
        actor=order_users["admin"],
        access_id=manager_access.pk,
        access_level=WarehouseUserAccess.AccessLevel.MANAGE,
        expected_version=manager_access.version,
    )
    result = release_stock_reservation(
        reservation_id=reservation.pk,
        actor=order_users["warehouse_manager"],
        expected_version=reservation.version,
        reason="Liberación autorizada",
    )
    assert result.reservation.status == StockReservation.Status.RELEASED


def test_commercial_cancellation_cannot_release_without_manage_access(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
):
    balance = StockBalance.objects.create(
        product=inventory_product,
        warehouse=inventory_warehouse,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("2"),
    )
    request = _approve_as_admin(order_request_factory(quantity=Decimal("2")), order_users["admin"])
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=order_users["warehouse_operator"],
        expected_request_version=request.version,
        preferred_warehouse_id=inventory_warehouse.pk,
        allow_cross_warehouse=False,
    ).reservation

    with pytest.raises(PermissionDenied, match="acceso"):
        cancel_commercial_request(
            request_id=request.pk,
            actor=order_users["operator"],
            expected_version=request.version,
            note="Cancelación sin autoridad de almacén",
        )
    request.refresh_from_db()
    reservation.refresh_from_db()
    balance.refresh_from_db()
    assert request.status == request.Status.APPROVED
    assert reservation.status == StockReservation.Status.RESERVED
    assert balance.reserved_quantity == Decimal("2")
