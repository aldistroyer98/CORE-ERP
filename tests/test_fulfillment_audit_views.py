import json
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from apps.audit.admin import FulfillmentAuditEventAdmin
from apps.audit.forms import FulfillmentAuditFilterForm
from apps.audit.models import FulfillmentAuditEvent
from apps.audit.services import record_fulfillment_event
from apps.fulfillment.models import FulfillmentOrder, PickingList
from apps.fulfillment.services import release_request_to_warehouse
from apps.inventory.models import StockBalance
from apps.orders.services import (
    approve_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
)
from apps.reservations.services import create_stock_reservation
from apps.shipping.models import Shipment
from apps.shipping.services import create_shipment
from apps.traceability.models import QualityStatus
from apps.warehouses.models import Warehouse

pytestmark = pytest.mark.django_db


@dataclass(frozen=True)
class FulfillmentAuditContext:
    admin_user: object
    manager_user: object
    auditor_user: object
    forbidden_user: object
    local_warehouse: Warehouse
    foreign_warehouse: Warehouse
    fulfillment: FulfillmentOrder
    picking_list: PickingList
    shipment: Shipment
    local_event: FulfillmentAuditEvent
    foreign_event: FulfillmentAuditEvent
    release_event: FulfillmentAuditEvent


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


def _event_ids(response) -> set[int]:
    return {event.pk for event in response.context["events"]}


@pytest.fixture
def fulfillment_audit_context(
    order_users,
    order_request_factory,
    inventory_product,
    inventory_warehouse,
):
    admin_user = order_users["admin"]
    manager_user = order_users["warehouse_manager"]
    manager_user.first_name = "María"
    manager_user.last_name = "Alcance"
    manager_user.save(update_fields=("first_name", "last_name"))

    StockBalance.objects.create(
        product=inventory_product,
        warehouse=inventory_warehouse,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("5"),
    )
    commercial_request = _approve_request(
        order_request_factory(
            actor=admin_user,
            advisor=admin_user,
            product=inventory_product,
            quantity=Decimal("2"),
        ),
        admin_user,
    )
    create_stock_reservation(
        commercial_request_id=commercial_request.pk,
        actor=admin_user,
        expected_request_version=commercial_request.version,
    )
    fulfillment = release_request_to_warehouse(
        commercial_request_id=commercial_request.pk,
        actor=admin_user,
        expected_request_version=commercial_request.version,
    ).fulfillment_order
    picking_list = fulfillment.picking_lists.get()
    shipment = create_shipment(
        fulfillment_order_id=fulfillment.pk,
        actor=admin_user,
        origin_warehouse=inventory_warehouse,
        shipment_type=Shipment.ShipmentType.COURIER,
    )
    foreign_warehouse = Warehouse.objects.create(
        code="AUD-WH-FOREIGN",
        name="Almacén fuera de alcance",
        warehouse_kind=Warehouse.WarehouseKind.GENERAL,
    )
    local_event = record_fulfillment_event(
        event_type=FulfillmentAuditEvent.EventType.STALE_VERSION_REJECTED,
        actor=admin_user,
        fulfillment_order=fulfillment,
        picking_list=picking_list,
        shipment=shipment,
        warehouse=inventory_warehouse,
        metadata={"operation": "audit-filter", "note": "área local"},
    )
    foreign_event = record_fulfillment_event(
        event_type=FulfillmentAuditEvent.EventType.WAREHOUSE_ACCESS_CHANGED,
        actor=manager_user,
        warehouse=foreign_warehouse,
        metadata={"operation": "scope-control"},
    )
    release_event = FulfillmentAuditEvent.objects.get(
        event_type=FulfillmentAuditEvent.EventType.FULFILLMENT_RELEASED,
        fulfillment_order=fulfillment,
    )
    return FulfillmentAuditContext(
        admin_user=admin_user,
        manager_user=manager_user,
        auditor_user=order_users["auditor"],
        forbidden_user=order_users["advisor"],
        local_warehouse=inventory_warehouse,
        foreign_warehouse=foreign_warehouse,
        fulfillment=fulfillment,
        picking_list=picking_list,
        shipment=shipment,
        local_event=local_event,
        foreign_event=foreign_event,
        release_event=release_event,
    )


def test_fulfillment_audit_route_enforces_permission_and_warehouse_scope(
    client,
    fulfillment_audit_context,
):
    context = fulfillment_audit_context
    url = reverse("audit:fulfillment-list")

    anonymous_response = client.get(url)
    assert anonymous_response.status_code == 302
    assert reverse("users:login") in anonymous_response.url

    client.force_login(context.forbidden_user)
    assert client.get(url).status_code == 403

    client.force_login(context.manager_user)
    manager_response = client.get(url)
    manager_ids = _event_ids(manager_response)
    assert manager_response.status_code == 200
    assert context.local_event.pk in manager_ids
    assert context.foreign_event.pk not in manager_ids
    assert context.release_event.pk not in manager_ids
    assert all(
        event.warehouse_id == context.local_warehouse.pk
        for event in manager_response.context["events"]
    )

    for global_user in (context.admin_user, context.auditor_user):
        client.force_login(global_user)
        response = client.get(url)
        assert response.status_code == 200
        assert response.templates[0].name == "audit/fulfillment_event_list.html"
        assert {context.local_event.pk, context.foreign_event.pk, context.release_event.pk} <= (
            _event_ids(response)
        )


def test_fulfillment_audit_list_applies_operational_filters(
    client,
    fulfillment_audit_context,
):
    context = fulfillment_audit_context
    client.force_login(context.admin_user)
    url = reverse("audit:fulfillment-list")

    exact_cases = (
        (
            {"event_type": FulfillmentAuditEvent.EventType.STALE_VERSION_REJECTED},
            context.local_event.pk,
            context.foreign_event.pk,
        ),
        ({"actor": "Alcance"}, context.foreign_event.pk, context.local_event.pk),
        (
            {"fulfillment": context.fulfillment.fulfillment_number.lower()},
            context.local_event.pk,
            context.foreign_event.pk,
        ),
        (
            {"shipment": context.shipment.shipment_number.lower()},
            context.local_event.pk,
            context.foreign_event.pk,
        ),
        (
            {"warehouse": "inv-wh-1"},
            context.local_event.pk,
            context.foreign_event.pk,
        ),
    )
    for query, included_id, excluded_id in exact_cases:
        response = client.get(url, query)
        assert response.status_code == 200
        assert included_id in _event_ids(response)
        assert excluded_id not in _event_ids(response)

    today = timezone.localdate()
    today_response = client.get(
        url,
        {
            "date_from": today.isoformat(),
            "date_to": today.isoformat(),
            "event_type": FulfillmentAuditEvent.EventType.STALE_VERSION_REJECTED,
            "page": "1",
        },
    )
    assert _event_ids(today_response) == {context.local_event.pk}
    assert "page=" not in today_response.context["pagination_query"]
    assert "event_type=STALE_VERSION_REJECTED" in today_response.context["pagination_query"]

    assert not _event_ids(client.get(url, {"date_from": (today + timedelta(days=1)).isoformat()}))
    assert not _event_ids(client.get(url, {"date_to": (today - timedelta(days=1)).isoformat()}))

    for invalid_query in (
        {"event_type": "NOT_AN_EVENT"},
        {"fulfillment": "FUL-invalid"},
        {"shipment": "SHP-invalid"},
        {"date_from": "not-a-date"},
    ):
        response = client.get(url, invalid_query)
        assert response.status_code == 200
        assert not _event_ids(response)


def test_fulfillment_audit_filter_form_exposes_choices_and_bootstrap_widgets():
    form = FulfillmentAuditFilterForm()

    assert tuple(dict(form.fields["event_type"].choices)) == (
        "",
        *FulfillmentAuditEvent.EventType.values,
    )
    assert form.fields["event_type"].widget.attrs["class"] == "form-select"
    for field_name in ("actor", "fulfillment", "shipment", "warehouse", "date_from", "date_to"):
        assert form.fields[field_name].widget.attrs["class"] == "form-control"
    assert form.fields["date_from"].widget.input_type == "date"
    assert form.fields["date_to"].widget.input_type == "date"

    invalid_form = FulfillmentAuditFilterForm(
        {"event_type": "NOT_AN_EVENT", "actor": "x" * 151, "date_to": "invalid"}
    )
    assert not invalid_form.is_valid()
    assert set(invalid_form.errors) == {"event_type", "actor", "date_to"}


def test_record_fulfillment_event_sanitizes_metadata_actor_and_relations(
    django_user_model,
    inventory_product,
    fulfillment_audit_context,
):
    context = fulfillment_audit_context
    event = record_fulfillment_event(
        event_type=FulfillmentAuditEvent.EventType.SHIPMENT_READY,
        actor=context.admin_user,
        fulfillment_order=context.fulfillment,
        picking_list=context.picking_list,
        shipment=context.shipment,
        warehouse=context.local_warehouse,
        metadata={
            "shipment_id": context.shipment.pk,
            "operation": "preparación" + "x" * 400,
            "password": "never-password",
            "api_token": "never-token",
            "details": {
                "status": "READY",
                "address_line_1": "Calle privada",
                "direccion_entrega": "Dirección privada",
                "postal_code": "00000",
                "request.post": "raw body",
                "file_content": "encoded payload",
                "binary": b"raw",
            },
            "items": [
                {
                    "product_id": inventory_product.pk,
                    "dirección": "No persistir",
                    "secret": "never-secret",
                },
                b"raw",
                BytesIO(b"file"),
            ],
        },
    )
    event.refresh_from_db()

    assert event.actor == context.admin_user
    assert event.fulfillment_order == context.fulfillment
    assert event.picking_list == context.picking_list
    assert event.shipment == context.shipment
    assert event.warehouse == context.local_warehouse
    assert event.metadata["shipment_id"] == context.shipment.pk
    assert event.metadata["details"] == {"status": "READY"}
    assert event.metadata["items"] == [{"product_id": inventory_product.pk}]
    assert len(event.metadata["operation"]) == 300
    serialized = json.dumps(event.metadata, ensure_ascii=False).lower()
    for forbidden in (
        "password",
        "token",
        "secret",
        "address",
        "direccion",
        "dirección",
        "postal",
        "request.post",
        "file_content",
        "binary",
        "calle privada",
        "raw body",
    ):
        assert forbidden not in serialized

    unsafe_direct_event = FulfillmentAuditEvent.objects.create(
        event_type=FulfillmentAuditEvent.EventType.SHIPMENT_DISPATCH_REJECTED,
        metadata={"authorization": "never", "operation": "revisión"},
    )
    assert unsafe_direct_event.metadata == {"operation": "revisión"}
    assert "revisión" in unsafe_direct_event.metadata_display
    assert "\\u00f3" not in unsafe_direct_event.metadata_display

    unsaved_actor = django_user_model(username="unsaved-audit-actor")
    actorless_event = record_fulfillment_event(
        event_type=FulfillmentAuditEvent.EventType.FULFILLMENT_RELEASE_REJECTED,
        actor=unsaved_actor,
        metadata={"reason": "invalid actor"},
    )
    assert actorless_event.actor_id is None


def test_fulfillment_audit_events_are_immutable_in_model_queryset_and_admin(
    rf,
    fulfillment_audit_context,
):
    context = fulfillment_audit_context
    event = context.local_event

    event.metadata = {"operation": "tampered"}
    with pytest.raises(ValidationError, match="inmutables"):
        event.save(update_fields=("metadata",))
    event.refresh_from_db()
    with pytest.raises(ValidationError, match="inmutables"):
        event.delete()
    with pytest.raises(ValidationError, match="inmutables"):
        FulfillmentAuditEvent.objects.filter(pk=event.pk).update(metadata={})
    with pytest.raises(ValidationError, match="inmutables"):
        FulfillmentAuditEvent.objects.filter(pk=event.pk).delete()
    assert FulfillmentAuditEvent.objects.filter(pk=event.pk).exists()
    assert event.get_event_type_display() in str(event)
    assert "área local" in event.metadata_display

    model_admin = admin.site._registry[FulfillmentAuditEvent]
    assert isinstance(model_admin, FulfillmentAuditEventAdmin)
    request = rf.get("/admin/audit/fulfillmentauditevent/")
    request.user = context.admin_user
    assert set(model_admin.readonly_fields) == {
        "created_at",
        "event_type",
        "fulfillment_order",
        "picking_list",
        "shipment",
        "warehouse",
        "actor",
        "metadata",
    }
    assert model_admin.has_add_permission(request) is False
    assert model_admin.has_change_permission(request, event) is False
    assert model_admin.has_delete_permission(request, event) is False


def test_release_and_shipment_flows_emit_minimum_linked_audit_events(
    fulfillment_audit_context,
):
    context = fulfillment_audit_context
    released_event = FulfillmentAuditEvent.objects.get(
        event_type=FulfillmentAuditEvent.EventType.FULFILLMENT_RELEASED,
        fulfillment_order=context.fulfillment,
    )
    picking_event = FulfillmentAuditEvent.objects.get(
        event_type=FulfillmentAuditEvent.EventType.PICKING_WAVE_CREATED,
        picking_list=context.picking_list,
    )
    shipment_event = FulfillmentAuditEvent.objects.get(
        event_type=FulfillmentAuditEvent.EventType.SHIPMENT_CREATED,
        shipment=context.shipment,
    )

    assert released_event.actor == context.admin_user
    assert released_event.fulfillment_order == context.fulfillment
    assert released_event.warehouse_id is None
    assert released_event.metadata == {
        "commercial_request_id": context.fulfillment.commercial_request_id,
        "reservation_id": context.fulfillment.reservation_id,
        "partial": False,
        "picking_list_count": 1,
    }
    assert picking_event.actor == context.admin_user
    assert picking_event.fulfillment_order == context.fulfillment
    assert picking_event.picking_list == context.picking_list
    assert picking_event.warehouse == context.local_warehouse
    assert picking_event.metadata == {"wave_number": 1, "line_count": 1}
    assert shipment_event.actor == context.admin_user
    assert shipment_event.fulfillment_order == context.fulfillment
    assert shipment_event.shipment == context.shipment
    assert shipment_event.warehouse == context.local_warehouse
