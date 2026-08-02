import pytest
from django.contrib import admin
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.utils import timezone

from apps.fulfillment.models import FulfillmentOrder
from apps.reservations.models import StockReservation
from apps.shipping.forms import ShipmentForm
from apps.shipping.models import (
    DeliveryEvidence,
    ReservationConsumption,
    Shipment,
    ShipmentLine,
    ShipmentPackage,
)
from apps.shipping.policies import visible_shipments
from apps.warehouses.models import Warehouse

pytestmark = pytest.mark.django_db


def _create_fulfillment(*, request, warehouse, actor) -> FulfillmentOrder:
    reservation = StockReservation(
        commercial_request=request,
        status=StockReservation.Status.RESERVED,
        reservation_mode=StockReservation.ReservationMode.FULL_ONLY,
        preferred_warehouse=warehouse,
        allow_cross_warehouse=False,
        request_version=request.version,
        reserved_at=timezone.now(),
        reserved_by=actor,
        created_by=actor,
        updated_by=actor,
    )
    reservation._reservation_service_write = True
    reservation.save(force_insert=True)
    fulfillment = FulfillmentOrder(
        commercial_request=request,
        reservation=reservation,
        status=FulfillmentOrder.Status.RELEASED_TO_WAREHOUSE,
        priority_snapshot=request.priority,
        requested_delivery_date_snapshot=request.requested_delivery_date,
        released_at=timezone.now(),
        released_by=actor,
        created_by=actor,
        updated_by=actor,
    )
    fulfillment._fulfillment_service_write = True
    fulfillment.save(force_insert=True)
    return fulfillment


def _create_shipment(*, fulfillment, warehouse, actor) -> Shipment:
    return Shipment.objects.create(
        fulfillment_order=fulfillment,
        origin_warehouse=warehouse,
        shipment_type=Shipment.ShipmentType.COMPANY_VEHICLE,
        created_by=actor,
        updated_by=actor,
    )


def test_shipment_validation_identifier_and_write_protection(
    inventory_actor,
    inventory_warehouse,
    order_request_factory,
):
    request = order_request_factory(actor=inventory_actor, advisor=inventory_actor)
    fulfillment = _create_fulfillment(
        request=request,
        warehouse=inventory_warehouse,
        actor=inventory_actor,
    )
    invalid = Shipment(
        fulfillment_order=fulfillment,
        origin_warehouse=inventory_warehouse,
        shipment_type=Shipment.ShipmentType.COURIER,
        allow_partial_dispatch=True,
        partial_dispatch_reason="",
        version=0,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )

    with pytest.raises(ValidationError) as exc_info:
        invalid.full_clean()
    assert set(exc_info.value.message_dict) >= {"partial_dispatch_reason", "version"}

    shipment = _create_shipment(
        fulfillment=fulfillment,
        warehouse=inventory_warehouse,
        actor=inventory_actor,
    )
    assert shipment.shipment_number == f"SHP-{shipment.pk:08d}"
    shipment.status = Shipment.Status.READY
    shipment.version += 1
    with pytest.raises(ValidationError, match="Estado y versión"):
        shipment.save()

    shipment._shipping_service_write = True
    shipment.save()
    shipment.carrier_name = "Edición directa no permitida"
    with pytest.raises(ValidationError, match="inmutable"):
        shipment.save()
    with pytest.raises(ValidationError, match="solo cambian mediante servicios"):
        Shipment.objects.filter(pk=shipment.pk).update(status=Shipment.Status.DISPATCHED)
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        Shipment.objects.filter(pk=shipment.pk).delete()
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        shipment.delete()


def test_shipment_form_scopes_warehouse_and_requires_partial_reason(
    inventory_warehouse,
    second_inventory_warehouse,
):
    scoped = Warehouse.objects.filter(pk=inventory_warehouse.pk)
    foreign = ShipmentForm(
        data={
            "origin_warehouse": second_inventory_warehouse.pk,
            "shipment_type": Shipment.ShipmentType.COURIER,
        },
        warehouse_queryset=scoped,
    )
    assert not foreign.is_valid()
    assert "origin_warehouse" in foreign.errors

    missing_reason = ShipmentForm(
        data={
            "origin_warehouse": inventory_warehouse.pk,
            "shipment_type": Shipment.ShipmentType.COURIER,
            "allow_partial_dispatch": True,
            "partial_dispatch_reason": "",
        },
        warehouse_queryset=scoped,
    )
    assert not missing_reason.is_valid()
    assert "partial_dispatch_reason" in missing_reason.errors

    valid = ShipmentForm(
        data={
            "origin_warehouse": inventory_warehouse.pk,
            "shipment_type": Shipment.ShipmentType.COURIER,
            "allow_partial_dispatch": True,
            "partial_dispatch_reason": "Entrega parcial autorizada",
            "tracking_reference": "FORM-001",
        },
        warehouse_queryset=scoped,
    )
    assert valid.is_valid(), valid.errors
    assert valid.cleaned_data["origin_warehouse"] == inventory_warehouse


def test_visible_shipments_allows_sales_advisor_only_their_requests(
    django_user_model,
    inventory_actor,
    inventory_warehouse,
    order_users,
    order_request_factory,
):
    advisor = order_users["advisor"]
    other_advisor = order_users["other_advisor"]
    own_request = order_request_factory(actor=inventory_actor, advisor=advisor)
    foreign_request = order_request_factory(actor=inventory_actor, advisor=other_advisor)
    own = _create_shipment(
        fulfillment=_create_fulfillment(
            request=own_request,
            warehouse=inventory_warehouse,
            actor=inventory_actor,
        ),
        warehouse=inventory_warehouse,
        actor=inventory_actor,
    )
    _create_shipment(
        fulfillment=_create_fulfillment(
            request=foreign_request,
            warehouse=inventory_warehouse,
            actor=inventory_actor,
        ),
        warehouse=inventory_warehouse,
        actor=inventory_actor,
    )

    assert list(visible_shipments(advisor)) == [own]
    assert not visible_shipments(AnonymousUser()).exists()
    inactive = django_user_model.objects.create_user(
        username="inactive-shipping-policy",
        email="inactive-shipping-policy@example.invalid",
        is_active=False,
    )
    assert not visible_shipments(inactive).exists()


def test_all_shipping_admin_models_are_strictly_read_only(inventory_actor):
    request = RequestFactory().get("/admin/shipping/")
    request.user = inventory_actor

    for model in (
        Shipment,
        ShipmentPackage,
        ShipmentLine,
        ReservationConsumption,
        DeliveryEvidence,
    ):
        model_admin = admin.site._registry[model]
        assert model_admin.has_add_permission(request) is False
        assert model_admin.has_change_permission(request) is False
        assert model_admin.has_delete_permission(request) is False
