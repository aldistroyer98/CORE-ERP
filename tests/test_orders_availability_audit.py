from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.audit.models import CommercialRequestAuditEvent
from apps.audit.services import record_commercial_request_event
from apps.inventory.models import StockBalance, StockLedgerEntry, StockMovement, StockMovementLine
from apps.orders.services import (
    approve_commercial_request,
    assign_commercial_request,
    cancel_commercial_request,
    get_commercial_request_availability,
    observe_commercial_request,
    reject_commercial_request,
    resubmit_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
    update_commercial_request_draft,
)
from apps.traceability.models import Batch, QualityStatus, SerialNumber

pytestmark = pytest.mark.django_db


def _inventory_state():
    return (
        StockMovement.objects.count(),
        StockMovementLine.objects.count(),
        StockLedgerEntry.objects.count(),
        list(
            StockBalance.objects.order_by("pk").values_list(
                "pk", "physical_quantity", "reserved_quantity", "blocked_quantity"
            )
        ),
    )


def test_none_product_availability_aggregates_warehouses_without_writes(
    order_request_factory,
    order_users,
    inventory_product,
    inventory_warehouse,
    second_inventory_warehouse,
):
    request = order_request_factory(quantity=Decimal("12"))
    StockBalance.objects.create(
        product=inventory_product,
        warehouse=inventory_warehouse,
        physical_quantity=Decimal("8"),
    )
    StockBalance.objects.create(
        product=inventory_product,
        warehouse=second_inventory_warehouse,
        physical_quantity=Decimal("3"),
    )
    before = _inventory_state()
    report = get_commercial_request_availability(
        request_id=request.pk, actor=order_users["advisor"]
    )
    assert report.lines[0].allocatable_quantity == Decimal("11")
    assert report.lines[0].shortage_quantity == Decimal("1")
    assert [item.quantity for item in report.lines[0].warehouses] == [Decimal("8"), Decimal("3")]
    assert _inventory_state() == before
    assert CommercialRequestAuditEvent.objects.filter(
        commercial_request=request,
        event_type=CommercialRequestAuditEvent.EventType.AVAILABILITY_VIEWED,
    ).exists()


def test_batch_availability_is_fefo_and_excludes_non_allocatable_stock(
    order_request_factory,
    order_users,
    batch_product,
    active_batch,
    inventory_warehouse,
):
    request = order_request_factory(product=batch_product, quantity=20)
    early = Batch.objects.create(
        product=batch_product,
        code="LOT-EARLY",
        manufacturing_date=timezone.localdate() - timedelta(days=100),
        expiry_date=timezone.localdate() + timedelta(days=30),
    )
    expired = Batch.objects.create(
        product=batch_product,
        code="LOT-EXPIRED",
        manufacturing_date=timezone.localdate() - timedelta(days=400),
        expiry_date=timezone.localdate() - timedelta(days=1),
    )
    blocked = Batch.objects.create(
        product=batch_product,
        code="LOT-BLOCKED",
        manufacturing_date=timezone.localdate() - timedelta(days=50),
        expiry_date=timezone.localdate() + timedelta(days=60),
    )
    for batch, status, physical, blocked_quantity in (
        (active_batch, QualityStatus.RELEASED, 7, 0),
        (early, QualityStatus.RELEASED, 5, 0),
        (expired, QualityStatus.RELEASED, 9, 0),
        (blocked, QualityStatus.BLOCKED, 11, 11),
    ):
        StockBalance.objects.create(
            product=batch_product,
            warehouse=inventory_warehouse,
            batch=batch,
            quality_status=status,
            physical_quantity=physical,
            blocked_quantity=blocked_quantity,
        )
    report = get_commercial_request_availability(
        request_id=request.pk, actor=order_users["advisor"]
    )
    line = report.lines[0]
    assert line.allocatable_quantity == Decimal("12")
    assert [item.batch_code for item in line.warehouses[0].fefo_batches] == [
        "LOT-EARLY",
        active_batch.code,
    ]


def test_serial_and_inactive_warehouse_stock_are_ignored(
    order_request_factory,
    order_users,
    serial_product,
    active_serial,
    inventory_warehouse,
    second_inventory_warehouse,
):
    request = order_request_factory(product=serial_product, quantity=2)
    StockBalance.objects.create(
        product=serial_product,
        warehouse=inventory_warehouse,
        serial_number=active_serial,
        quality_status=QualityStatus.BLOCKED,
        physical_quantity=1,
        blocked_quantity=1,
    )
    other_serial = SerialNumber.objects.create(
        product=serial_product, serial_number="SN-INACTIVE-WAREHOUSE"
    )
    StockBalance.objects.create(
        product=serial_product,
        warehouse=second_inventory_warehouse,
        serial_number=other_serial,
        physical_quantity=1,
    )
    second_inventory_warehouse.is_active = False
    second_inventory_warehouse.save()
    report = get_commercial_request_availability(
        request_id=request.pk, actor=order_users["advisor"]
    )
    assert report.lines[0].allocatable_quantity == 0
    assert report.lines[0].shortage_quantity == 2


def test_all_commercial_audit_event_types_and_sanitized_metadata(
    order_request_factory, order_users
):
    request = order_request_factory()
    line = request.lines.get()
    update_commercial_request_draft(
        request_id=request.pk,
        actor=order_users["advisor"],
        expected_version=1,
        cleaned_data={"internal_notes": "Actualizada"},
        line_data=[{"product": line.product, "requested_quantity": 4, "notes": "Actualizada"}],
    )
    request.refresh_from_db()
    submit_commercial_request(
        request_id=request.pk,
        actor=order_users["advisor"],
        expected_version=request.version,
    )
    request.refresh_from_db()
    assign_commercial_request(
        request_id=request.pk,
        actor=order_users["operator"],
        operator=order_users["operator"],
        expected_version=request.version,
    )
    request.refresh_from_db()
    start_commercial_request_review(
        request_id=request.pk,
        actor=order_users["operator"],
        expected_version=request.version,
    )
    request.refresh_from_db()
    observe_commercial_request(
        request_id=request.pk,
        actor=order_users["operator"],
        expected_version=request.version,
        note="Corregir",
    )
    request.refresh_from_db()
    resubmit_commercial_request(
        request_id=request.pk,
        actor=order_users["advisor"],
        expected_version=request.version,
    )
    request.refresh_from_db()
    start_commercial_request_review(
        request_id=request.pk,
        actor=order_users["operator"],
        expected_version=request.version,
    )
    request.refresh_from_db()
    approve_commercial_request(
        request_id=request.pk,
        actor=order_users["operator"],
        expected_version=request.version,
    )
    get_commercial_request_availability(request_id=request.pk, actor=order_users["operator"])

    rejected = order_request_factory()
    submit_commercial_request(
        request_id=rejected.pk, actor=order_users["advisor"], expected_version=1
    )
    start_commercial_request_review(
        request_id=rejected.pk, actor=order_users["operator"], expected_version=2
    )
    reject_commercial_request(
        request_id=rejected.pk,
        actor=order_users["operator"],
        expected_version=3,
        note="Rechazo de prueba",
    )
    cancelled = order_request_factory()
    cancel_commercial_request(
        request_id=cancelled.pk,
        actor=order_users["advisor"],
        expected_version=1,
        note="Cancelación de prueba",
    )
    stale = order_request_factory()
    with pytest.raises(ValidationError):
        submit_commercial_request(
            request_id=stale.pk,
            actor=order_users["advisor"],
            expected_version=99,
        )
    with pytest.raises(ValidationError):
        approve_commercial_request(
            request_id=stale.pk,
            actor=order_users["operator"],
            expected_version=1,
        )

    event_types = set(CommercialRequestAuditEvent.objects.values_list("event_type", flat=True))
    assert event_types == set(CommercialRequestAuditEvent.EventType.values)
    explicit = record_commercial_request_event(
        CommercialRequestAuditEvent.EventType.REQUEST_UPDATED,
        commercial_request=request,
        actor=order_users["operator"],
        metadata={
            "password": "not-stored",
            "token": "not-stored",
            "cookie": "not-stored",
            "secret": "not-stored",
            "safe": "kept",
        },
    )
    assert explicit.metadata == {"safe": "kept"}
    submitted_event = CommercialRequestAuditEvent.objects.filter(
        commercial_request=request,
        event_type=CommercialRequestAuditEvent.EventType.REQUEST_SUBMITTED,
    ).first()
    assert request.address_line_1_snapshot not in str(submitted_event.metadata)


def test_every_operation_keeps_inventory_unchanged(order_request_factory, order_users):
    request = order_request_factory()
    before = _inventory_state()
    created_after_baseline = order_request_factory()
    assert _inventory_state() == before
    cancel_commercial_request(
        request_id=created_after_baseline.pk,
        actor=order_users["advisor"],
        expected_version=1,
        note="Cancelación sin inventario",
    )
    assert _inventory_state() == before
    line = request.lines.get()
    update_commercial_request_draft(
        request_id=request.pk,
        actor=order_users["advisor"],
        expected_version=1,
        cleaned_data={"internal_notes": "Edición"},
        line_data=[{"product": line.product, "requested_quantity": 3, "notes": ""}],
    )
    request.refresh_from_db()
    submit_commercial_request(
        request_id=request.pk, actor=order_users["advisor"], expected_version=request.version
    )
    request.refresh_from_db()
    start_commercial_request_review(
        request_id=request.pk, actor=order_users["operator"], expected_version=request.version
    )
    request.refresh_from_db()
    observe_commercial_request(
        request_id=request.pk,
        actor=order_users["operator"],
        expected_version=request.version,
        note="Corregir",
    )
    request.refresh_from_db()
    resubmit_commercial_request(
        request_id=request.pk, actor=order_users["advisor"], expected_version=request.version
    )
    request.refresh_from_db()
    start_commercial_request_review(
        request_id=request.pk, actor=order_users["operator"], expected_version=request.version
    )
    request.refresh_from_db()
    approve_commercial_request(
        request_id=request.pk, actor=order_users["operator"], expected_version=request.version
    )
    get_commercial_request_availability(request_id=request.pk, actor=order_users["operator"])
    assert _inventory_state() == before
    assert request.lines.get().product_id == line.product_id
    assert not hasattr(request, "warehouse_id")

    rejected = order_request_factory()
    submit_commercial_request(
        request_id=rejected.pk, actor=order_users["advisor"], expected_version=1
    )
    start_commercial_request_review(
        request_id=rejected.pk, actor=order_users["operator"], expected_version=2
    )
    reject_commercial_request(
        request_id=rejected.pk,
        actor=order_users["operator"],
        expected_version=3,
        note="Rechazo sin inventario",
    )
    assert _inventory_state() == before
