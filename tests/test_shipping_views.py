from dataclasses import dataclass
from decimal import Decimal

import pytest
from django.contrib.auth.models import Permission
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.forms import HiddenInput
from django.test import Client
from django.urls import resolve, reverse
from django.utils import timezone

from apps.audit.models import FulfillmentAuditEvent
from apps.fulfillment.models import FulfillmentOrder, Package, PickingList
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
from apps.inventory.models import StockBalance, StockMovement
from apps.orders.services import (
    approve_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
)
from apps.reservations.models import StockReservation
from apps.reservations.services import create_stock_reservation
from apps.shipping.models import (
    DeliveryEvidence,
    ReservationConsumption,
    Shipment,
    ShipmentLine,
    ShipmentPackage,
)
from apps.shipping.services import (
    create_shipment,
    dispatch_shipment,
    prepare_shipment_from_packages,
)
from apps.traceability.models import QualityStatus
from apps.warehouses.models import Warehouse, WarehouseUserAccess

pytestmark = pytest.mark.django_db


@dataclass
class ShippingViewContext:
    user: object
    local_warehouse: Warehouse
    foreign_warehouse: Warehouse
    local_fulfillment: FulfillmentOrder
    foreign_fulfillment: FulfillmentOrder
    local_shipment: Shipment
    foreign_shipment: Shipment


@dataclass
class ShippingActionContext:
    user: object
    warehouse: Warehouse
    fulfillment: FulfillmentOrder
    reservation: StockReservation
    package: Package
    shipment: Shipment
    balance: StockBalance


def _grant_permissions(user, *permissions: str) -> None:
    user.user_permissions.add(
        *Permission.objects.filter(
            content_type__app_label__in=("fulfillment", "shipping"),
            codename__in=permissions,
        )
    )


def _grant_warehouse_access(
    *,
    user,
    warehouse,
    actor,
    level=WarehouseUserAccess.AccessLevel.OPERATE,
) -> WarehouseUserAccess:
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


def _response_messages(response) -> list[str]:
    return [str(message) for message in get_messages(response.wsgi_request)]


def _assert_followed_to_detail(response, shipment) -> None:
    assert response.status_code == 200
    assert response.redirect_chain == [(reverse("shipping:detail", args=(shipment.pk,)), 302)]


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
    picking_list = PickingList(
        fulfillment_order=fulfillment,
        warehouse=warehouse,
        wave_number=1,
        created_by=actor,
        updated_by=actor,
    )
    picking_list._fulfillment_service_write = True
    picking_list.save(force_insert=True)
    return fulfillment


@pytest.fixture
def shipping_view_context(
    django_user_model,
    inventory_actor,
    inventory_warehouse,
    second_inventory_warehouse,
    order_request_factory,
):
    user = django_user_model.objects.create_user(
        username="shipping-scoped-user",
        email="shipping-scoped@example.invalid",
        password="TestPass!2468",
    )
    _grant_permissions(
        user,
        "view_fulfillment_orders",
        "view_shipment",
        "create_shipment",
        "prepare_shipment",
        "dispatch_shipment",
        "confirm_delivery",
        "upload_delivery_evidence",
    )
    _grant_warehouse_access(
        user=user,
        warehouse=inventory_warehouse,
        actor=inventory_actor,
    )

    local_request = order_request_factory(
        actor=inventory_actor,
        advisor=inventory_actor,
    )
    foreign_request = order_request_factory(
        actor=inventory_actor,
        advisor=inventory_actor,
    )
    local_fulfillment = _create_fulfillment(
        request=local_request,
        warehouse=inventory_warehouse,
        actor=inventory_actor,
    )
    foreign_fulfillment = _create_fulfillment(
        request=foreign_request,
        warehouse=second_inventory_warehouse,
        actor=inventory_actor,
    )
    local_shipment = Shipment.objects.create(
        fulfillment_order=local_fulfillment,
        origin_warehouse=inventory_warehouse,
        shipment_type=Shipment.ShipmentType.COMPANY_VEHICLE,
        carrier_name="Transporte local",
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    foreign_shipment = Shipment.objects.create(
        fulfillment_order=foreign_fulfillment,
        origin_warehouse=second_inventory_warehouse,
        shipment_type=Shipment.ShipmentType.COURIER,
        carrier_name="Transporte ajeno",
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    return ShippingViewContext(
        user=user,
        local_warehouse=inventory_warehouse,
        foreign_warehouse=second_inventory_warehouse,
        local_fulfillment=local_fulfillment,
        foreign_fulfillment=foreign_fulfillment,
        local_shipment=local_shipment,
        foreign_shipment=foreign_shipment,
    )


@pytest.fixture
def shipping_action_context(
    django_user_model,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    user = django_user_model.objects.create_user(
        username="shipping-action-user",
        email="shipping-action@example.invalid",
        password="TestPass!2468",
    )
    _grant_permissions(
        user,
        "view_fulfillment_orders",
        "view_shipment",
        "create_shipment",
        "prepare_shipment",
        "dispatch_shipment",
        "confirm_delivery",
        "upload_delivery_evidence",
    )
    _grant_warehouse_access(
        user=user,
        warehouse=inventory_warehouse,
        actor=inventory_actor,
        level=WarehouseUserAccess.AccessLevel.MANAGE,
    )

    inventory_warehouse.allows_commercial_reservations = True
    inventory_warehouse.save(update_fields=("allows_commercial_reservations",))
    balance = StockBalance.objects.create(
        product=inventory_product,
        warehouse=inventory_warehouse,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("10"),
    )
    request = _approve_request(
        order_request_factory(
            actor=inventory_actor,
            advisor=inventory_actor,
            product=inventory_product,
            quantity=Decimal("5"),
        ),
        inventory_actor,
    )
    reservation = create_stock_reservation(
        commercial_request_id=request.pk,
        actor=inventory_actor,
        expected_request_version=request.version,
        preferred_warehouse_id=inventory_warehouse.pk,
        allow_cross_warehouse=False,
    ).reservation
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
    verifier = django_user_model.objects.create_superuser(
        username="shipping-action-verifier",
        email="shipping-action-verifier@example.invalid",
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
        origin_warehouse_id=inventory_warehouse.pk,
        package_type=Package.PackageType.BOX,
        actor=inventory_actor,
        expected_version=fulfillment.version,
    ).package
    package = add_picking_line_to_package(
        package_id=package.pk,
        picking_line_id=line.pk,
        quantity=Decimal("5"),
        actor=inventory_actor,
        expected_version=package.version,
    ).package
    package = seal_package(
        package_id=package.pk,
        actor=inventory_actor,
        expected_version=package.version,
        seal_number="HTTP-001",
    ).package
    fulfillment.refresh_from_db()
    complete_packing(
        fulfillment_order_id=fulfillment.pk,
        actor=inventory_actor,
        expected_version=fulfillment.version,
    )
    fulfillment.refresh_from_db()
    shipment = create_shipment(
        fulfillment_order_id=fulfillment.pk,
        actor=user,
        origin_warehouse=inventory_warehouse,
        shipment_type=Shipment.ShipmentType.COMPANY_VEHICLE,
        tracking_reference="HTTP-FLOW",
    )
    balance.refresh_from_db()
    return ShippingActionContext(
        user=user,
        warehouse=inventory_warehouse,
        fulfillment=fulfillment,
        reservation=reservation,
        package=package,
        shipment=shipment,
        balance=balance,
    )


def test_shipping_named_routes_are_stable(shipping_view_context):
    context = shipping_view_context
    expected_routes = {
        "shipping:list": "/shipping/",
        "shipping:create": f"/shipping/new/{context.local_fulfillment.pk}/",
        "shipping:detail": f"/shipping/{context.local_shipment.pk}/",
        "shipping:prepare": f"/shipping/{context.local_shipment.pk}/prepare/",
        "shipping:dispatch": f"/shipping/{context.local_shipment.pk}/dispatch/",
        "shipping:deliver": f"/shipping/{context.local_shipment.pk}/deliver/",
        "shipping:evidence": f"/shipping/{context.local_shipment.pk}/evidence/",
    }
    for view_name, expected_path in expected_routes.items():
        args = (
            ()
            if view_name == "shipping:list"
            else (
                context.local_fulfillment.pk
                if view_name == "shipping:create"
                else context.local_shipment.pk,
            )
        )
        path = reverse(view_name, args=args)
        assert path == expected_path
        assert resolve(path).view_name == view_name


def test_shipping_pages_require_authentication_and_functional_permission(
    client,
    django_user_model,
    shipping_view_context,
):
    context = shipping_view_context
    list_url = reverse("shipping:list")
    detail_url = reverse("shipping:detail", args=(context.local_shipment.pk,))
    create_url = reverse("shipping:create", args=(context.local_fulfillment.pk,))

    for url in (list_url, detail_url, create_url):
        assert client.get(url).status_code == 302

    unauthorized = django_user_model.objects.create_user(
        username="shipping-without-permission",
        email="shipping-no-permission@example.invalid",
        password="TestPass!2468",
    )
    client.force_login(unauthorized)
    for url in (list_url, detail_url, create_url):
        assert client.get(url).status_code == 403


def test_list_detail_and_create_render_only_the_users_warehouse(
    client,
    shipping_view_context,
):
    context = shipping_view_context
    client.force_login(context.user)

    listing = client.get(reverse("shipping:list"))
    assert listing.status_code == 200
    assert [template.name for template in listing.templates if template.name][0] == (
        "shipping/shipment_list.html"
    )
    assert list(listing.context["shipments"]) == [context.local_shipment]
    assert context.local_shipment.shipment_number.encode() in listing.content
    assert context.foreign_shipment.shipment_number.encode() not in listing.content

    detail = client.get(reverse("shipping:detail", args=(context.local_shipment.pk,)))
    assert detail.status_code == 200
    assert "shipping/shipment_detail.html" in {
        template.name for template in detail.templates if template.name
    }
    assert detail.context["shipment"] == context.local_shipment

    create = client.get(reverse("shipping:create", args=(context.local_fulfillment.pk,)))
    assert create.status_code == 200
    assert "shipping/shipment_form.html" in {
        template.name for template in create.templates if template.name
    }
    assert list(create.context["form"].fields["origin_warehouse"].queryset) == [
        context.local_warehouse
    ]


def test_detail_action_forms_carry_hidden_current_expected_version(
    client,
    shipping_view_context,
):
    context = shipping_view_context
    client.force_login(context.user)
    response = client.get(reverse("shipping:detail", args=(context.local_shipment.pk,)))

    assert response.status_code == 200
    for form_name in ("prepare_form", "dispatch_form", "delivery_form"):
        form = response.context[form_name]
        assert form.initial["expected_version"] == context.local_shipment.version
        assert isinstance(form.fields["expected_version"].widget, HiddenInput)


def test_foreign_shipment_ids_and_fulfillment_url_are_not_visible(
    client,
    shipping_view_context,
):
    context = shipping_view_context
    client.force_login(context.user)

    assert (
        client.get(reverse("shipping:detail", args=(context.foreign_shipment.pk,))).status_code
        == 404
    )
    assert (
        client.get(reverse("shipping:create", args=(context.foreign_fulfillment.pk,))).status_code
        == 404
    )
    foreign_action_payloads = {
        "shipping:prepare": {"expected_version": context.foreign_shipment.version},
        "shipping:dispatch": {"expected_version": context.foreign_shipment.version},
        "shipping:deliver": {
            "expected_version": context.foreign_shipment.version,
            "received_by_name": "Persona ajena",
        },
        "shipping:evidence": {
            "evidence_type": "OTHER",
            "reference_text": "Referencia ajena",
        },
    }
    for view_name, payload in foreign_action_payloads.items():
        url = reverse(view_name, args=(context.foreign_shipment.pk,))
        assert client.post(url, payload).status_code == 404


def test_create_rejects_a_foreign_warehouse_id_and_accepts_the_local_one(
    client,
    shipping_view_context,
):
    context = shipping_view_context
    client.force_login(context.user)
    url = reverse("shipping:create", args=(context.local_fulfillment.pk,))
    initial_count = Shipment.objects.count()
    payload = {
        "shipment_type": Shipment.ShipmentType.COMPANY_VEHICLE,
        "origin_warehouse": context.foreign_warehouse.pk,
    }

    rejected = client.post(url, payload)
    assert rejected.status_code == 400
    assert Shipment.objects.count() == initial_count
    assert rejected.context["form"].errors["origin_warehouse"]

    payload["origin_warehouse"] = context.local_warehouse.pk
    accepted = client.post(url, payload)
    assert accepted.status_code == 302
    created = Shipment.objects.latest("pk")
    assert accepted.url == reverse("shipping:detail", args=(created.pk,))
    assert created.fulfillment_order == context.local_fulfillment
    assert created.origin_warehouse == context.local_warehouse


@pytest.mark.parametrize(
    "view_name",
    ("shipping:prepare", "shipping:dispatch", "shipping:deliver", "shipping:evidence"),
)
def test_shipping_mutation_routes_do_not_accept_get(
    client,
    shipping_view_context,
    view_name,
):
    context = shipping_view_context
    client.force_login(context.user)
    response = client.get(reverse(view_name, args=(context.local_shipment.pk,)))
    assert response.status_code == 405
    assert set(response.headers["Allow"].split(", ")) == {"POST", "OPTIONS"}


@pytest.mark.parametrize(
    ("view_name", "target", "payload"),
    (
        (
            "shipping:create",
            "fulfillment",
            {
                "shipment_type": Shipment.ShipmentType.COMPANY_VEHICLE,
                "origin_warehouse": "local",
            },
        ),
        ("shipping:prepare", "shipment", {"expected_version": 1}),
        ("shipping:dispatch", "shipment", {"expected_version": 1}),
        (
            "shipping:deliver",
            "shipment",
            {"expected_version": 1, "received_by_name": "Persona receptora"},
        ),
        (
            "shipping:evidence",
            "shipment",
            {"evidence_type": "OTHER", "reference_text": "Constancia externa"},
        ),
    ),
)
def test_every_shipping_mutation_requires_csrf(
    shipping_view_context,
    view_name,
    target,
    payload,
):
    context = shipping_view_context
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(context.user)
    if payload.get("origin_warehouse") == "local":
        payload = {**payload, "origin_warehouse": context.local_warehouse.pk}
    target_id = (
        context.local_fulfillment.pk if target == "fulfillment" else context.local_shipment.pk
    )

    response = csrf_client.post(reverse(view_name, args=(target_id,)), payload)

    assert response.status_code == 403


@pytest.mark.parametrize(
    ("codename", "view_name", "payload"),
    (
        ("prepare_shipment", "shipping:prepare", {"expected_version": 1}),
        ("dispatch_shipment", "shipping:dispatch", {"expected_version": 1}),
        (
            "confirm_delivery",
            "shipping:deliver",
            {"expected_version": 1, "received_by_name": "Recepción"},
        ),
        (
            "upload_delivery_evidence",
            "shipping:evidence",
            {"evidence_type": "OTHER", "reference_text": "Referencia"},
        ),
    ),
)
def test_each_shipping_action_requires_its_specific_permission(
    client,
    shipping_view_context,
    codename,
    view_name,
    payload,
):
    context = shipping_view_context
    permission = Permission.objects.get(
        content_type__app_label="shipping",
        codename=codename,
    )
    context.user.user_permissions.remove(permission)
    client.force_login(context.user)

    response = client.post(
        reverse(view_name, args=(context.local_shipment.pk,)),
        payload,
    )

    assert response.status_code == 403


def test_detail_prepare_form_exposes_only_the_matching_sealed_package(
    client,
    shipping_action_context,
):
    context = shipping_action_context
    client.force_login(context.user)

    response = client.get(reverse("shipping:detail", args=(context.shipment.pk,)))

    assert response.status_code == 200
    assert list(response.context["prepare_form"].fields["packages"].queryset) == [context.package]


def test_prepare_http_rejects_invalid_and_stale_then_succeeds_idempotently(
    client,
    shipping_action_context,
):
    context = shipping_action_context
    client.force_login(context.user)
    url = reverse("shipping:prepare", args=(context.shipment.pk,))
    draft_version = context.shipment.version

    invalid = client.post(url, {"expected_version": draft_version})
    context.shipment.refresh_from_db()
    assert context.shipment.status == Shipment.Status.DRAFT
    assert "Revise los paquetes y la versión" in " ".join(_response_messages(invalid))

    stale = client.post(
        url,
        {
            "expected_version": draft_version + 1,
            "packages": [context.package.pk],
        },
    )
    context.shipment.refresh_from_db()
    assert context.shipment.status == Shipment.Status.DRAFT
    assert "versión" in " ".join(_response_messages(stale)).lower()
    assert FulfillmentAuditEvent.objects.filter(
        shipment=context.shipment,
        event_type=FulfillmentAuditEvent.EventType.STALE_VERSION_REJECTED,
    ).exists()

    prepared = client.post(
        url,
        {
            "expected_version": draft_version,
            "packages": [context.package.pk],
        },
        follow=True,
    )
    context.shipment.refresh_from_db()
    _assert_followed_to_detail(prepared, context.shipment)
    assert context.shipment.status == Shipment.Status.READY
    assert context.shipment.version == draft_version + 1
    assert ShipmentPackage.objects.filter(shipment=context.shipment).count() == 1
    assert ShipmentLine.objects.filter(shipment=context.shipment).count() == 1
    assert "preparado y congelado" in " ".join(_response_messages(prepared))

    repeated = client.post(
        url,
        {
            "expected_version": draft_version,
            "packages": [context.package.pk],
        },
    )
    assert ShipmentPackage.objects.filter(shipment=context.shipment).count() == 1
    assert ShipmentLine.objects.filter(shipment=context.shipment).count() == 1
    assert "ya estaba preparado" in " ".join(_response_messages(repeated))


def test_cancelled_shipment_keeps_history_and_package_can_prepare_a_new_shipment(
    shipping_action_context,
):
    context = shipping_action_context
    first = prepare_shipment_from_packages(
        shipment_id=context.shipment.pk,
        package_ids=[context.package.pk],
        actor=context.user,
        expected_version=context.shipment.version,
    ).shipment
    original_membership = ShipmentPackage.objects.get(shipment=first)
    original_line = ShipmentLine.objects.get(shipment=first)

    # This is the internal transition used by pre-dispatch cancellation. There
    # is intentionally no public standalone cancellation endpoint.
    first.status = Shipment.Status.CANCELLED_BEFORE_DISPATCH
    first.version += 1
    first.updated_by = context.user
    first._shipping_service_write = True
    first.full_clean()
    first.save()

    second = create_shipment(
        fulfillment_order_id=context.fulfillment.pk,
        actor=context.user,
        origin_warehouse=context.warehouse,
        shipment_type=Shipment.ShipmentType.COURIER,
    )
    second = prepare_shipment_from_packages(
        shipment_id=second.pk,
        package_ids=[context.package.pk],
        actor=context.user,
        expected_version=second.version,
    ).shipment

    original_membership.refresh_from_db()
    original_line.refresh_from_db()
    assert first.status == Shipment.Status.CANCELLED_BEFORE_DISPATCH
    assert second.status == Shipment.Status.READY
    assert original_membership.shipment == first
    assert original_line.shipment == first
    assert ShipmentPackage.objects.filter(package=context.package).count() == 2
    assert ShipmentLine.objects.filter(package_item=original_line.package_item).count() == 2
    assert context.package.status == Package.Status.SEALED
    assert not StockMovement.objects.exists()
    assert not ReservationConsumption.objects.exists()


def test_dispatch_http_rejects_stale_then_updates_stock_once(
    client,
    shipping_action_context,
):
    context = shipping_action_context
    context.shipment = prepare_shipment_from_packages(
        shipment_id=context.shipment.pk,
        package_ids=[context.package.pk],
        actor=context.user,
        expected_version=context.shipment.version,
    ).shipment
    ready_version = context.shipment.version
    client.force_login(context.user)
    url = reverse("shipping:dispatch", args=(context.shipment.pk,))
    availability_before = context.balance.available_quantity

    stale = client.post(
        url,
        {"expected_version": ready_version + 1},
    )
    context.shipment.refresh_from_db()
    context.balance.refresh_from_db()
    assert context.shipment.status == Shipment.Status.READY
    assert context.balance.physical_quantity == Decimal("10")
    assert context.balance.reserved_quantity == Decimal("5")
    assert not StockMovement.objects.exists()
    assert not ReservationConsumption.objects.exists()
    assert "versión" in " ".join(_response_messages(stale)).lower()

    dispatched = client.post(
        url,
        {"expected_version": ready_version},
        follow=True,
    )
    context.shipment.refresh_from_db()
    context.balance.refresh_from_db()
    _assert_followed_to_detail(dispatched, context.shipment)
    assert context.shipment.status == Shipment.Status.DISPATCHED
    assert context.balance.physical_quantity == Decimal("5")
    assert context.balance.reserved_quantity == Decimal("0")
    assert context.balance.available_quantity == availability_before
    assert StockMovement.objects.count() == 1
    assert ReservationConsumption.objects.count() == 1
    assert "Despacho confirmado de forma atómica" in " ".join(_response_messages(dispatched))

    repeated = client.post(
        url,
        {"expected_version": ready_version},
    )
    assert StockMovement.objects.count() == 1
    assert ReservationConsumption.objects.count() == 1
    assert "ya estaba despachado" in " ".join(_response_messages(repeated))


def test_delivery_http_rejects_invalid_and_stale_then_is_idempotent(
    client,
    shipping_action_context,
):
    context = shipping_action_context
    prepared = prepare_shipment_from_packages(
        shipment_id=context.shipment.pk,
        package_ids=[context.package.pk],
        actor=context.user,
        expected_version=context.shipment.version,
    ).shipment
    context.shipment = dispatch_shipment(
        shipment_id=prepared.pk,
        actor=context.user,
        expected_version=prepared.version,
    ).shipment
    dispatched_version = context.shipment.version
    client.force_login(context.user)
    url = reverse("shipping:deliver", args=(context.shipment.pk,))

    invalid = client.post(
        url,
        {"expected_version": dispatched_version, "received_by_name": ""},
    )
    context.shipment.refresh_from_db()
    assert context.shipment.status == Shipment.Status.DISPATCHED
    assert "Revise los datos de entrega" in " ".join(_response_messages(invalid))

    stale = client.post(
        url,
        {
            "expected_version": dispatched_version + 1,
            "received_by_name": "Recepción válida",
        },
    )
    context.shipment.refresh_from_db()
    assert context.shipment.status == Shipment.Status.DISPATCHED
    assert "versión" in " ".join(_response_messages(stale)).lower()

    delivered = client.post(
        url,
        {
            "expected_version": dispatched_version,
            "received_by_name": "María Receptora",
            "delivery_notes": "Entrega conforme por HTTP",
        },
        follow=True,
    )
    context.shipment.refresh_from_db()
    context.fulfillment.refresh_from_db()
    _assert_followed_to_detail(delivered, context.shipment)
    assert context.shipment.status == Shipment.Status.DELIVERED
    assert context.shipment.received_by_name == "María Receptora"
    assert context.shipment.delivery_notes == "Entrega conforme por HTTP"
    assert context.fulfillment.status == FulfillmentOrder.Status.DELIVERED
    assert "Entrega confirmada" in " ".join(_response_messages(delivered))

    repeated = client.post(
        url,
        {
            "expected_version": dispatched_version,
            "received_by_name": "Valor ignorado",
        },
    )
    context.shipment.refresh_from_db()
    assert context.shipment.received_by_name == "María Receptora"
    assert "ya estaba confirmada" in " ".join(_response_messages(repeated))


def test_evidence_http_rejects_wrong_state_and_bad_file_then_stores_valid_pdf(
    client,
    settings,
    tmp_path,
    shipping_action_context,
):
    settings.MEDIA_ROOT = tmp_path
    context = shipping_action_context
    client.force_login(context.user)
    url = reverse("shipping:evidence", args=(context.shipment.pk,))

    wrong_state = client.post(
        url,
        {
            "evidence_type": DeliveryEvidence.EvidenceType.OTHER,
            "reference_text": "Constancia previa",
        },
    )
    assert not DeliveryEvidence.objects.exists()
    assert "despacho confirmado" in " ".join(_response_messages(wrong_state)).lower()

    prepared = prepare_shipment_from_packages(
        shipment_id=context.shipment.pk,
        package_ids=[context.package.pk],
        actor=context.user,
        expected_version=context.shipment.version,
    ).shipment
    context.shipment = dispatch_shipment(
        shipment_id=prepared.pk,
        actor=context.user,
        expected_version=prepared.version,
    ).shipment

    empty = client.post(
        url,
        {"evidence_type": DeliveryEvidence.EvidenceType.OTHER},
    )
    assert not DeliveryEvidence.objects.exists()
    assert "no cumple las validaciones" in " ".join(_response_messages(empty))

    invalid_file = SimpleUploadedFile(
        "spoofed.pdf",
        b"not-a-pdf",
        content_type="application/pdf",
    )
    invalid = client.post(
        url,
        {
            "evidence_type": DeliveryEvidence.EvidenceType.RECEIPT,
            "file": invalid_file,
        },
    )
    assert not DeliveryEvidence.objects.exists()
    assert "no cumple las validaciones" in " ".join(_response_messages(invalid))

    valid_file = SimpleUploadedFile(
        "proof.pdf",
        b"%PDF-1.7\nshipping-http-evidence",
        content_type="application/pdf",
    )
    accepted = client.post(
        url,
        {
            "evidence_type": DeliveryEvidence.EvidenceType.RECEIPT,
            "file": valid_file,
            "notes": "Archivo recibido por la vista",
        },
        follow=True,
    )
    evidence = DeliveryEvidence.objects.get()
    _assert_followed_to_detail(accepted, context.shipment)
    assert evidence.shipment == context.shipment
    assert evidence.uploaded_by == context.user
    assert evidence.file.storage.exists(evidence.file.name)
    assert evidence.file.name.startswith(f"delivery_evidence/{context.shipment.pk}/")
    assert "Evidencia de entrega registrada" in " ".join(_response_messages(accepted))
