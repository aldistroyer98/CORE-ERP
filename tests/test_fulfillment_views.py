from dataclasses import dataclass
from decimal import Decimal

import pytest
from django.contrib.auth.models import AnonymousUser, Permission
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import resolve, reverse

from apps.fulfillment.models import FulfillmentOrder, Package, PickingLine, PickingList
from apps.fulfillment.policies import (
    ensure_fulfillment_visible,
    ensure_picking_visible,
    is_global_fulfillment_reader,
    require_active_permission,
    visible_fulfillment_orders,
    visible_packages,
    visible_picking_lists,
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
from apps.inventory.models import StockBalance
from apps.orders.services import (
    approve_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
)
from apps.reservations.services import create_stock_reservation
from apps.shipping.models import Shipment
from apps.shipping.services import (
    confirm_shipment_delivery,
    create_shipment,
    dispatch_shipment,
    prepare_shipment_from_packages,
)
from apps.traceability.models import QualityStatus
from apps.warehouses.models import WarehouseUserAccess

pytestmark = pytest.mark.django_db


@dataclass
class ReservedContext:
    actor: object
    request: object
    reservation: object
    balance: StockBalance


@dataclass
class FulfillmentContext(ReservedContext):
    fulfillment: FulfillmentOrder
    picking: PickingList
    line: PickingLine
    operator: object
    manager: object


@dataclass
class PackageContext(FulfillmentContext):
    package: Package


def _grant_permissions(user, *permission_names: str) -> None:
    permissions = []
    for permission_name in permission_names:
        app_label, codename = permission_name.split(".", maxsplit=1)
        permissions.append(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    user.user_permissions.add(*permissions)


def _grant_access(*, user, warehouse, actor, level="OPERATE") -> WarehouseUserAccess:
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


def _build_reserved(
    *, actor, product, warehouse, order_request_factory, quantity="2", advisor=None
):
    balance = StockBalance.objects.create(
        product=product,
        warehouse=warehouse,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=Decimal("10"),
    )
    commercial_request = _approve_request(
        order_request_factory(
            actor=actor,
            advisor=advisor or actor,
            product=product,
            quantity=Decimal(quantity),
        ),
        actor,
    )
    reservation = create_stock_reservation(
        commercial_request_id=commercial_request.pk,
        actor=actor,
        expected_request_version=commercial_request.version,
        preferred_warehouse_id=warehouse.pk,
        allow_cross_warehouse=False,
    ).reservation
    return ReservedContext(actor, commercial_request, reservation, balance)


def _release(reserved, *, operator, manager) -> FulfillmentContext:
    fulfillment = release_request_to_warehouse(
        commercial_request_id=reserved.request.pk,
        actor=reserved.actor,
        expected_request_version=reserved.request.version,
    ).fulfillment_order
    picking = fulfillment.picking_lists.get()
    return FulfillmentContext(
        reserved.actor,
        reserved.request,
        reserved.reservation,
        reserved.balance,
        fulfillment,
        picking,
        picking.lines.get(),
        operator,
        manager,
    )


def _pick_and_verify(context: FulfillmentContext) -> FulfillmentContext:
    picking = start_picking(
        picking_list_id=context.picking.pk,
        actor=context.operator,
        expected_version=context.picking.version,
    ).picking_list
    picking = record_picked_quantity(
        picking_line_id=context.line.pk,
        quantity=context.line.reserved_quantity_snapshot,
        actor=context.operator,
        expected_version=picking.version,
    ).picking_list
    picking = complete_picking(
        picking_list_id=picking.pk,
        actor=context.operator,
        expected_version=picking.version,
    ).picking_list
    picking = verify_picking(
        picking_list_id=picking.pk,
        actor=context.manager,
        expected_version=picking.version,
        verification_notes="Control independiente conforme",
    ).picking_list
    context.fulfillment.refresh_from_db()
    context.line.refresh_from_db()
    context.picking = picking
    return context


def _create_open_package(context: FulfillmentContext) -> PackageContext:
    package = create_package(
        fulfillment_order_id=context.fulfillment.pk,
        origin_warehouse_id=context.picking.warehouse_id,
        package_type=Package.PackageType.BOX,
        actor=context.manager,
        expected_version=context.fulfillment.version,
        notes="Embalaje HTTP",
    ).package
    context.fulfillment.refresh_from_db()
    return PackageContext(**vars(context), package=package)


def _message_texts(response) -> list[str]:
    return [str(message) for message in response.wsgi_request._messages]


@pytest.fixture
def reserved_context(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    order_request_factory,
):
    return _build_reserved(
        actor=inventory_actor,
        product=inventory_product,
        warehouse=inventory_warehouse,
        order_request_factory=order_request_factory,
    )


@pytest.fixture
def released_context(reserved_context, order_users):
    return _release(
        reserved_context,
        operator=order_users["warehouse_operator"],
        manager=order_users["warehouse_manager"],
    )


@pytest.fixture
def verified_context(released_context):
    return _pick_and_verify(released_context)


@pytest.fixture
def open_package_context(verified_context):
    return _create_open_package(verified_context)


@pytest.fixture
def filled_package_context(open_package_context):
    context = open_package_context
    context.package = add_picking_line_to_package(
        package_id=context.package.pk,
        picking_line_id=context.line.pk,
        quantity=context.line.verified_quantity,
        actor=context.manager,
        expected_version=context.package.version,
    ).package
    return context


@pytest.fixture
def packed_context(filled_package_context):
    context = filled_package_context
    context.package = seal_package(
        package_id=context.package.pk,
        actor=context.manager,
        expected_version=context.package.version,
        seal_number="SELLO-HTTP",
    ).package
    context.fulfillment.refresh_from_db()
    context.fulfillment = complete_packing(
        fulfillment_order_id=context.fulfillment.pk,
        actor=context.manager,
        expected_version=context.fulfillment.version,
    ).fulfillment_order
    return context


@pytest.fixture
def delivered_context(packed_context):
    context = packed_context
    shipment = create_shipment(
        fulfillment_order_id=context.fulfillment.pk,
        actor=context.manager,
        origin_warehouse=context.picking.warehouse,
        shipment_type=Shipment.ShipmentType.COMPANY_VEHICLE,
    )
    shipment = prepare_shipment_from_packages(
        shipment_id=shipment.pk,
        package_ids=[context.package.pk],
        actor=context.manager,
        expected_version=shipment.version,
    ).shipment
    shipment = dispatch_shipment(
        shipment_id=shipment.pk,
        actor=context.manager,
        expected_version=shipment.version,
    ).shipment
    confirm_shipment_delivery(
        shipment_id=shipment.pk,
        actor=context.manager,
        expected_version=shipment.version,
        received_by_name="Recepción de prueba",
    )
    context.fulfillment.refresh_from_db()
    return context


def test_named_routes_are_stable(released_context, filled_package_context):
    context = released_context
    package = filled_package_context.package
    item = package.items.get()
    expected = {
        "fulfillment:list": ((), "/fulfillment/"),
        "fulfillment:pending": ((), "/fulfillment/pending/"),
        "fulfillment:detail": (
            (context.fulfillment.pk,),
            f"/fulfillment/{context.fulfillment.pk}/",
        ),
        "fulfillment:release-to-warehouse": (
            (context.request.pk,),
            f"/orders/{context.request.pk}/release-to-warehouse/",
        ),
        "fulfillment:picking-list": ((), "/picking/"),
        "fulfillment:picking-mine": ((), "/picking/mine/"),
        "fulfillment:picking-detail": ((context.picking.pk,), f"/picking/{context.picking.pk}/"),
        "fulfillment:picking-assign": (
            (context.picking.pk,),
            f"/picking/{context.picking.pk}/assign/",
        ),
        "fulfillment:picking-start": (
            (context.picking.pk,),
            f"/picking/{context.picking.pk}/start/",
        ),
        "fulfillment:picking-record": (
            (context.picking.pk,),
            f"/picking/{context.picking.pk}/record/",
        ),
        "fulfillment:picking-complete": (
            (context.picking.pk,),
            f"/picking/{context.picking.pk}/complete/",
        ),
        "fulfillment:picking-verify": (
            (context.picking.pk,),
            f"/picking/{context.picking.pk}/verify/",
        ),
        "fulfillment:picking-discrepancy": (
            (context.picking.pk,),
            f"/picking/{context.picking.pk}/discrepancy/",
        ),
        "fulfillment:picking-reopen": (
            (context.picking.pk,),
            f"/picking/{context.picking.pk}/reopen/",
        ),
        "fulfillment:new-picking-wave": (
            (context.fulfillment.pk,),
            f"/fulfillment/{context.fulfillment.pk}/new-picking-wave/",
        ),
        "fulfillment:packing": ((context.fulfillment.pk,), f"/packing/{context.fulfillment.pk}/"),
        "fulfillment:package-create": (
            (context.fulfillment.pk,),
            f"/packing/{context.fulfillment.pk}/packages/new/",
        ),
        "fulfillment:package-detail": ((package.pk,), f"/packages/{package.pk}/"),
        "fulfillment:package-item-add": ((package.pk,), f"/packages/{package.pk}/items/add/"),
        "fulfillment:package-item-remove": (
            (package.pk, item.pk),
            f"/packages/{package.pk}/items/{item.pk}/remove/",
        ),
        "fulfillment:package-seal": ((package.pk,), f"/packages/{package.pk}/seal/"),
        "fulfillment:package-reopen": ((package.pk,), f"/packages/{package.pk}/reopen/"),
        "fulfillment:packing-complete": (
            (context.fulfillment.pk,),
            f"/fulfillment/{context.fulfillment.pk}/complete-packing/",
        ),
        "fulfillment:cancel": (
            (context.fulfillment.pk,),
            f"/fulfillment/{context.fulfillment.pk}/cancel/",
        ),
        "fulfillment:close": (
            (context.fulfillment.pk,),
            f"/fulfillment/{context.fulfillment.pk}/close/",
        ),
    }
    for view_name, (args, path) in expected.items():
        assert reverse(view_name, args=args) == path
        assert resolve(path).view_name == view_name


def test_pages_require_authentication_and_functional_permission(
    client,
    django_user_model,
    released_context,
):
    context = released_context
    urls = (
        reverse("fulfillment:list"),
        reverse("fulfillment:pending"),
        reverse("fulfillment:detail", args=(context.fulfillment.pk,)),
        reverse("fulfillment:picking-list"),
        reverse("fulfillment:picking-detail", args=(context.picking.pk,)),
        reverse("fulfillment:packing", args=(context.fulfillment.pk,)),
    )
    for url in urls:
        assert client.get(url).status_code == 302

    unauthorized = django_user_model.objects.create_user(
        username="fulfillment-no-permission",
        email="fulfillment-no-permission@example.invalid",
        password="TestPass!2468",
    )
    client.force_login(unauthorized)
    for url in urls:
        assert client.get(url).status_code == 403


def test_list_search_status_and_detail_forms(client, released_context):
    context = released_context
    client.force_login(context.actor)

    by_number = client.get(
        reverse("fulfillment:list"),
        {"q": context.fulfillment.fulfillment_number, "status": context.fulfillment.status},
    )
    assert by_number.status_code == 200
    assert list(by_number.context["fulfillment_orders"]) == [context.fulfillment]
    assert by_number.context["pagination_query"].startswith("q=")

    by_customer = client.get(reverse("fulfillment:list"), {"q": "Cliente de Prueba"})
    assert list(by_customer.context["fulfillment_orders"]) == [context.fulfillment]
    assert not list(
        client.get(reverse("fulfillment:list"), {"q": "sin-coincidencia"}).context[
            "fulfillment_orders"
        ]
    )
    assert list(
        client.get(reverse("fulfillment:list"), {"status": "NO_EXISTE"}).context[
            "fulfillment_orders"
        ]
    ) == [context.fulfillment]

    detail = client.get(reverse("fulfillment:detail", args=(context.fulfillment.pk,)))
    assert detail.status_code == 200
    assert detail.context["version_form"].initial["expected_version"] == context.fulfillment.version
    assert detail.context["reason_form"].initial["expected_version"] == context.fulfillment.version
    assert not detail.context["package_form"].fields["origin_warehouse"].queryset.exists()


def test_scoped_visibility_hides_foreign_fulfillment_picking_and_package(
    client,
    django_user_model,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    second_inventory_warehouse,
    order_request_factory,
    order_users,
):
    local = _release(
        _build_reserved(
            actor=inventory_actor,
            product=inventory_product,
            warehouse=inventory_warehouse,
            order_request_factory=order_request_factory,
        ),
        operator=order_users["warehouse_operator"],
        manager=order_users["warehouse_manager"],
    )
    foreign = _release(
        _build_reserved(
            actor=inventory_actor,
            product=inventory_product,
            warehouse=second_inventory_warehouse,
            order_request_factory=order_request_factory,
        ),
        operator=order_users["warehouse_operator"],
        manager=order_users["warehouse_manager"],
    )
    user = django_user_model.objects.create_user(
        username="fulfillment-scoped",
        email="fulfillment-scoped@example.invalid",
        password="TestPass!2468",
    )
    _grant_permissions(user, "fulfillment.view_fulfillment_orders")
    _grant_access(user=user, warehouse=inventory_warehouse, actor=inventory_actor)
    for number, context in enumerate((local, foreign), start=1):
        package = Package(
            fulfillment_order=context.fulfillment,
            origin_warehouse=context.picking.warehouse,
            package_number=number,
            package_type=Package.PackageType.BOX,
            created_by=inventory_actor,
            updated_by=inventory_actor,
        )
        package._fulfillment_service_write = True
        package.full_clean()
        package.save(force_insert=True)
        context.package = package

    client.force_login(user)
    listing = client.get(reverse("fulfillment:list"))
    assert list(listing.context["fulfillment_orders"]) == [local.fulfillment]
    assert (
        client.get(reverse("fulfillment:detail", args=(local.fulfillment.pk,))).status_code == 200
    )
    assert (
        client.get(reverse("fulfillment:detail", args=(foreign.fulfillment.pk,))).status_code == 404
    )
    assert (
        client.get(reverse("fulfillment:picking-detail", args=(local.picking.pk,))).status_code
        == 200
    )
    assert (
        client.get(reverse("fulfillment:picking-detail", args=(foreign.picking.pk,))).status_code
        == 404
    )
    assert (
        client.get(reverse("fulfillment:package-detail", args=(local.package.pk,))).status_code
        == 200
    )
    assert (
        client.get(reverse("fulfillment:package-detail", args=(foreign.package.pk,))).status_code
        == 404
    )


def test_policy_contracts_for_anonymous_inactive_and_missing_permissions(
    django_user_model,
    open_package_context,
):
    context = open_package_context
    anonymous = AnonymousUser()
    assert not visible_fulfillment_orders(anonymous).exists()
    assert not visible_picking_lists(anonymous).exists()
    assert not visible_packages(anonymous).exists()
    with pytest.raises(PermissionDenied, match="usuario activo"):
        require_active_permission(anonymous, "fulfillment.view_fulfillment_orders")

    user = django_user_model.objects.create_user(
        username="fulfillment-policy-no-permission",
        email="fulfillment-policy-no-permission@example.invalid",
        password="TestPass!2468",
    )
    assert not visible_fulfillment_orders(user).exists()
    assert not visible_picking_lists(user).exists()
    assert not visible_packages(user).exists()
    with pytest.raises(PermissionDenied, match="No tienes permiso"):
        require_active_permission(user, "fulfillment.view_fulfillment_orders")
    with pytest.raises(PermissionDenied, match="orden de fulfillment"):
        ensure_fulfillment_visible(actor=user, fulfillment_order=context.fulfillment)
    with pytest.raises(PermissionDenied, match="lista de picking"):
        ensure_picking_visible(actor=user, picking_list=context.picking)

    user.is_active = False
    user.save(update_fields=("is_active",))
    assert not visible_fulfillment_orders(user).exists()
    assert not visible_picking_lists(user).exists()
    assert not visible_packages(user).exists()


def test_policy_global_all_requests_and_own_request_visibility(
    django_user_model,
    inventory_actor,
    inventory_product,
    second_inventory_warehouse,
    order_request_factory,
    order_users,
    open_package_context,
):
    context = open_package_context
    auditor = order_users["auditor"]
    assert is_global_fulfillment_reader(auditor)
    assert visible_fulfillment_orders(auditor).filter(pk=context.fulfillment.pk).exists()
    assert visible_picking_lists(auditor).filter(pk=context.picking.pk).exists()
    assert visible_packages(auditor).filter(pk=context.package.pk).exists()

    sales_operator = order_users["operator"]
    assert visible_fulfillment_orders(sales_operator).filter(pk=context.fulfillment.pk).exists()

    advisor = django_user_model.objects.create_user(
        username="fulfillment-own-advisor",
        email="fulfillment-own-advisor@example.invalid",
        password="TestPass!2468",
    )
    _grant_permissions(
        advisor,
        "fulfillment.view_fulfillment_orders",
        "orders.view_own_commercial_request",
    )
    own_context = _release(
        _build_reserved(
            actor=inventory_actor,
            advisor=advisor,
            product=inventory_product,
            warehouse=second_inventory_warehouse,
            order_request_factory=order_request_factory,
        ),
        operator=order_users["warehouse_operator"],
        manager=order_users["warehouse_manager"],
    )
    assert list(visible_fulfillment_orders(advisor)) == [own_context.fulfillment]
    assert not visible_picking_lists(advisor).exists()


def test_pending_release_form_stale_version_and_success(client, reserved_context):
    context = reserved_context
    client.force_login(context.actor)
    pending = client.get(reverse("fulfillment:pending"))
    assert pending.status_code == 200
    assert list(pending.context["commercial_requests"]) == [context.request]

    url = reverse("fulfillment:release-to-warehouse", args=(context.request.pk,))
    page = client.get(url)
    assert page.status_code == 200
    assert page.context["form"].initial["expected_request_version"] == context.request.version

    missing_partial_reason = client.post(
        url,
        {"expected_request_version": context.request.version, "allow_partial_reservation": "on"},
    )
    assert missing_partial_reason.status_code == 400
    assert missing_partial_reason.context["form"].errors["partial_reason"]

    stale = client.post(url, {"expected_request_version": context.request.version - 1})
    assert stale.status_code == 400
    assert stale.context["form"].non_field_errors()
    assert not FulfillmentOrder.objects.exists()

    accepted = client.post(url, {"expected_request_version": context.request.version})
    fulfillment = FulfillmentOrder.objects.get()
    assert accepted.status_code == 302
    assert accepted.url == reverse("fulfillment:detail", args=(fulfillment.pk,))


def test_release_rethrows_real_warehouse_permission_denial(
    client,
    django_user_model,
    reserved_context,
):
    context = reserved_context
    user = django_user_model.objects.create_user(
        username="release-without-warehouse",
        email="release-without-warehouse@example.invalid",
        password="TestPass!2468",
    )
    _grant_permissions(
        user,
        "fulfillment.release_to_warehouse",
        "orders.view_approved_commercial_requests",
    )
    client.force_login(user)
    url = reverse("fulfillment:release-to-warehouse", args=(context.request.pk,))

    assert client.get(url).status_code == 200
    assert (
        client.post(url, {"expected_request_version": context.request.version}).status_code == 403
    )
    assert not FulfillmentOrder.objects.exists()


def test_new_wave_reports_idempotency_and_terminal_error(client, released_context):
    context = released_context
    client.force_login(context.actor)
    wave_url = reverse("fulfillment:new-picking-wave", args=(context.fulfillment.pk,))

    repeated = client.post(wave_url)
    assert repeated.status_code == 302
    assert any("No había asignaciones nuevas" in text for text in _message_texts(repeated))

    cancel = client.post(
        reverse("fulfillment:cancel", args=(context.fulfillment.pk,)),
        {"expected_version": context.fulfillment.version, "reason": "Cancelación controlada"},
    )
    assert cancel.status_code == 302
    rejected = client.post(wave_url)
    assert rejected.status_code == 302
    assert any("terminal" in text for text in _message_texts(rejected))


def test_picking_lists_filters_mine_and_detail_form_querysets(client, released_context):
    context = released_context
    client.force_login(context.manager)
    assignment = client.post(
        reverse("fulfillment:picking-assign", args=(context.picking.pk,)),
        {"expected_version": context.picking.version, "assigned_to": context.operator.pk},
    )
    assert assignment.status_code == 302
    context.picking.refresh_from_db()

    listing = client.get(
        reverse("fulfillment:picking-list"),
        {"status": PickingList.Status.ASSIGNED},
    )
    assert list(listing.context["picking_lists"]) == [context.picking]
    assert not list(
        client.get(
            reverse("fulfillment:picking-list"),
            {"status": PickingList.Status.VERIFIED},
        ).context["picking_lists"]
    )

    client.force_login(context.operator)
    mine = client.get(reverse("fulfillment:picking-mine"))
    assert list(mine.context["picking_lists"]) == [context.picking]
    detail = client.get(reverse("fulfillment:picking-detail", args=(context.picking.pk,)))
    assert detail.status_code == 200
    assert (
        detail.context["assignment_form"]
        .fields["assigned_to"]
        .queryset.filter(pk=context.operator.pk)
        .exists()
    )
    assert list(detail.context["record_form"].fields["picking_line"].queryset) == [context.line]
    assert list(detail.context["discrepancy_form"].fields["picking_line"].queryset) == [
        context.line
    ]


def test_generic_picking_actions_cover_invalid_success_idempotent_error_and_denial(
    client,
    released_context,
):
    context = released_context
    assign_url = reverse("fulfillment:picking-assign", args=(context.picking.pk,))
    client.force_login(context.manager)

    invalid = client.post(assign_url, {"assigned_to": context.operator.pk})
    assert invalid.status_code == 302
    assert any("no son válidos" in text for text in _message_texts(invalid))

    assigned = client.post(
        assign_url,
        {"expected_version": context.picking.version, "assigned_to": context.operator.pk},
    )
    assert any("asignado correctamente" in text for text in _message_texts(assigned))
    context.picking.refresh_from_db()

    repeated = client.post(
        assign_url,
        {"expected_version": 1, "assigned_to": context.operator.pk},
    )
    assert any("ya estaba aplicada" in text for text in _message_texts(repeated))

    start_url = reverse("fulfillment:picking-start", args=(context.picking.pk,))
    denied = client.post(start_url, {"expected_version": context.picking.version})
    assert denied.status_code == 403

    client.force_login(context.operator)
    started = client.post(start_url, {"expected_version": context.picking.version})
    assert started.status_code == 302
    assert any("iniciado correctamente" in text for text in _message_texts(started))
    context.picking.refresh_from_db()
    repeated_start = client.post(start_url, {"expected_version": 1})
    assert any("ya estaba aplicada" in text for text in _message_texts(repeated_start))

    incomplete = client.post(
        reverse("fulfillment:picking-complete", args=(context.picking.pk,)),
        {"expected_version": context.picking.version},
    )
    assert any("recogerse completamente" in text for text in _message_texts(incomplete))


def test_record_picking_valid_invalid_stale_and_wrong_picker(client, released_context):
    context = released_context
    context.picking = start_picking(
        picking_list_id=context.picking.pk,
        actor=context.operator,
        expected_version=context.picking.version,
    ).picking_list
    url = reverse("fulfillment:picking-record", args=(context.picking.pk,))
    client.force_login(context.operator)

    invalid = client.post(
        url,
        {"expected_version": context.picking.version, "picking_line": "", "quantity": "1"},
    )
    assert any("no son válidos" in text for text in _message_texts(invalid))

    original_version = context.picking.version
    accepted = client.post(
        url,
        {
            "expected_version": original_version,
            "picking_line": context.line.pk,
            "quantity": "1",
        },
    )
    assert any("registrada" in text for text in _message_texts(accepted))
    context.picking.refresh_from_db()

    stale = client.post(
        url,
        {
            "expected_version": original_version,
            "picking_line": context.line.pk,
            "quantity": "2",
        },
    )
    assert any("versión actual" in text for text in _message_texts(stale))

    client.force_login(context.manager)
    denied = client.post(
        url,
        {
            "expected_version": context.picking.version,
            "picking_line": context.line.pk,
            "quantity": "2",
        },
    )
    assert denied.status_code == 403


def test_discrepancy_and_reopen_http_flow(client, released_context):
    context = released_context
    context.picking = start_picking(
        picking_list_id=context.picking.pk,
        actor=context.manager,
        expected_version=context.picking.version,
    ).picking_list
    discrepancy_url = reverse("fulfillment:picking-discrepancy", args=(context.picking.pk,))
    client.force_login(context.manager)

    invalid = client.post(
        discrepancy_url,
        {
            "expected_version": context.picking.version,
            "picking_line": context.line.pk,
            "discrepancy_type": PickingLine.DiscrepancyType.NOT_FOUND,
            "reason": "",
        },
    )
    assert any("no es válida" in text for text in _message_texts(invalid))

    reported = client.post(
        discrepancy_url,
        {
            "expected_version": context.picking.version,
            "picking_line": context.line.pk,
            "discrepancy_type": PickingLine.DiscrepancyType.NOT_FOUND,
            "reason": "Ubicación vacía",
        },
    )
    assert any("registrada" in text for text in _message_texts(reported))
    context.picking.refresh_from_db()

    repeated = client.post(
        discrepancy_url,
        {
            "expected_version": 1,
            "picking_line": context.line.pk,
            "discrepancy_type": PickingLine.DiscrepancyType.NOT_FOUND,
            "reason": "Ubicación vacía",
        },
    )
    assert any("registrada" in text for text in _message_texts(repeated))

    reopen_url = reverse("fulfillment:picking-reopen", args=(context.picking.pk,))
    invalid_reopen = client.post(reopen_url, {"expected_version": context.picking.version})
    assert any("no son válidos" in text for text in _message_texts(invalid_reopen))
    reopened = client.post(
        reopen_url,
        {"expected_version": context.picking.version, "reason": "Conteo físico repetido"},
    )
    assert any("reabierto correctamente" in text for text in _message_texts(reopened))


def test_complete_and_verify_picking_http_flow(client, released_context, inventory_actor):
    context = released_context
    client.force_login(context.manager)
    start = client.post(
        reverse("fulfillment:picking-start", args=(context.picking.pk,)),
        {"expected_version": context.picking.version},
    )
    assert start.status_code == 302
    context.picking.refresh_from_db()
    client.post(
        reverse("fulfillment:picking-record", args=(context.picking.pk,)),
        {
            "expected_version": context.picking.version,
            "picking_line": context.line.pk,
            "quantity": context.line.reserved_quantity_snapshot,
        },
    )
    context.picking.refresh_from_db()
    complete_url = reverse("fulfillment:picking-complete", args=(context.picking.pk,))
    completed = client.post(complete_url, {"expected_version": context.picking.version})
    assert any("completado correctamente" in text for text in _message_texts(completed))
    context.picking.refresh_from_db()
    repeated = client.post(complete_url, {"expected_version": 1})
    assert any("ya estaba aplicada" in text for text in _message_texts(repeated))

    verify_url = reverse("fulfillment:picking-verify", args=(context.picking.pk,))
    denied = client.post(
        verify_url,
        {"expected_version": context.picking.version, "verification_notes": "Autocontrol"},
    )
    assert denied.status_code == 403

    client.force_login(inventory_actor)
    verified = client.post(
        verify_url,
        {
            "expected_version": context.picking.version,
            "verification_notes": "Verificación independiente HTTP",
        },
    )
    assert any("verificado correctamente" in text for text in _message_texts(verified))
    context.picking.refresh_from_db()
    assert context.picking.verification_notes == "Verificación independiente HTTP"
    repeated_verify = client.post(
        verify_url,
        {"expected_version": 1, "verification_notes": "Ignorada por idempotencia"},
    )
    assert any("ya estaba aplicada" in text for text in _message_texts(repeated_verify))


def test_packing_pages_forms_and_create_package_branches(client, verified_context):
    context = verified_context
    client.force_login(context.manager)
    packing = client.get(reverse("fulfillment:packing", args=(context.fulfillment.pk,)))
    assert packing.status_code == 200
    assert list(packing.context["package_form"].fields["origin_warehouse"].queryset) == [
        context.picking.warehouse
    ]
    assert (
        packing.context["version_form"].initial["expected_version"] == context.fulfillment.version
    )

    url = reverse("fulfillment:package-create", args=(context.fulfillment.pk,))
    invalid = client.post(
        url,
        {
            "expected_version": context.fulfillment.version,
            "origin_warehouse": 999999,
            "package_type": Package.PackageType.BOX,
        },
    )
    assert any("no son válidos" in text for text in _message_texts(invalid))

    stale = client.post(
        url,
        {
            "expected_version": context.fulfillment.version - 1,
            "origin_warehouse": context.picking.warehouse_id,
            "package_type": Package.PackageType.BOX,
        },
    )
    assert any("versión actual" in text for text in _message_texts(stale))

    accepted = client.post(
        url,
        {
            "expected_version": context.fulfillment.version,
            "origin_warehouse": context.picking.warehouse_id,
            "package_type": Package.PackageType.COOLER,
            "weight_kg": "2.500",
            "length_cm": "30",
            "width_cm": "20",
            "height_cm": "15",
            "seal_number": "PRE-001",
            "notes": "Cadena de frío",
        },
    )
    package = Package.objects.get()
    assert accepted.status_code == 302
    assert accepted.url == reverse("fulfillment:package-detail", args=(package.pk,))
    assert package.package_type == Package.PackageType.COOLER


def test_add_and_remove_package_item_http_branches(client, open_package_context):
    context = open_package_context
    client.force_login(context.manager)
    detail = client.get(reverse("fulfillment:package-detail", args=(context.package.pk,)))
    assert detail.status_code == 200
    assert list(detail.context["item_form"].fields["picking_line"].queryset) == [context.line]
    assert detail.context["seal_form"].initial["expected_version"] == context.package.version

    add_url = reverse("fulfillment:package-item-add", args=(context.package.pk,))
    invalid = client.post(
        add_url,
        {"expected_version": context.package.version, "picking_line": "", "quantity": "1"},
    )
    assert any("no es válido" in text for text in _message_texts(invalid))

    accepted = client.post(
        add_url,
        {
            "expected_version": context.package.version,
            "picking_line": context.line.pk,
            "quantity": context.line.verified_quantity,
        },
    )
    assert any("agregado" in text for text in _message_texts(accepted))
    context.package.refresh_from_db()
    item = context.package.items.get()

    excessive = client.post(
        add_url,
        {
            "expected_version": context.package.version,
            "picking_line": context.line.pk,
            "quantity": "1",
        },
    )
    assert any("supera" in text for text in _message_texts(excessive))

    remove_url = reverse(
        "fulfillment:package-item-remove",
        args=(context.package.pk, item.pk),
    )
    stale = client.post(remove_url, {"expected_version": context.package.version - 1})
    assert any("versión actual" in text for text in _message_texts(stale))
    invalid_remove = client.post(remove_url, {})
    assert invalid_remove.status_code == 302
    assert context.package.items.filter(pk=item.pk).exists()
    accepted_remove = client.post(remove_url, {"expected_version": context.package.version})
    assert any("retirado" in text for text in _message_texts(accepted_remove))
    assert not context.package.items.exists()
    assert (
        client.post(
            reverse("fulfillment:package-item-remove", args=(context.package.pk, 999999)),
            {"expected_version": context.package.version},
        ).status_code
        == 404
    )


def test_seal_and_reopen_package_http_branches(client, filled_package_context):
    context = filled_package_context
    client.force_login(context.manager)
    seal_url = reverse("fulfillment:package-seal", args=(context.package.pk,))
    sealed = client.post(
        seal_url,
        {"expected_version": context.package.version, "seal_number": "SELLO-VISTA"},
    )
    assert any("sellado correctamente" in text for text in _message_texts(sealed))
    context.package.refresh_from_db()
    assert context.package.seal_number == "SELLO-VISTA"

    repeated = client.post(seal_url, {"expected_version": 1, "seal_number": "OTRO"})
    assert any("ya estaba aplicada" in text for text in _message_texts(repeated))

    reopen_url = reverse("fulfillment:package-reopen", args=(context.package.pk,))
    invalid = client.post(reopen_url, {"expected_version": context.package.version})
    assert any("no son válidos" in text for text in _message_texts(invalid))
    reopened = client.post(
        reopen_url,
        {"expected_version": context.package.version, "reason": "Revisión de empaque"},
    )
    assert any("reabierto correctamente" in text for text in _message_texts(reopened))
    context.package.refresh_from_db()
    assert context.package.status == Package.Status.OPEN


def test_empty_package_seal_and_unready_complete_packing_report_errors(
    client,
    open_package_context,
):
    context = open_package_context
    client.force_login(context.manager)
    seal = client.post(
        reverse("fulfillment:package-seal", args=(context.package.pk,)),
        {"expected_version": context.package.version, "seal_number": "VACÍO"},
    )
    assert any("vacío" in text for text in _message_texts(seal))

    complete = client.post(
        reverse("fulfillment:packing-complete", args=(context.fulfillment.pk,)),
        {"expected_version": context.fulfillment.version},
    )
    assert any("sellados" in text for text in _message_texts(complete))
    invalid_complete = client.post(
        reverse("fulfillment:packing-complete", args=(context.fulfillment.pk,)),
        {},
    )
    assert invalid_complete.status_code == 302


def test_complete_packing_success_and_idempotency(client, filled_package_context):
    context = filled_package_context
    context.package = seal_package(
        package_id=context.package.pk,
        actor=context.manager,
        expected_version=context.package.version,
    ).package
    context.fulfillment.refresh_from_db()
    client.force_login(context.manager)
    url = reverse("fulfillment:packing-complete", args=(context.fulfillment.pk,))
    completed = client.post(url, {"expected_version": context.fulfillment.version})
    assert any("completado correctamente" in text for text in _message_texts(completed))
    context.fulfillment.refresh_from_db()
    assert context.fulfillment.status == FulfillmentOrder.Status.PACKED

    repeated = client.post(url, {"expected_version": 1})
    assert any("completado correctamente" in text for text in _message_texts(repeated))


def test_cancel_fulfillment_invalid_stale_success_and_idempotency(client, released_context):
    context = released_context
    context.picking = start_picking(
        picking_list_id=context.picking.pk,
        actor=context.manager,
        expected_version=context.picking.version,
    ).picking_list
    context.fulfillment.refresh_from_db()
    client.force_login(context.manager)
    url = reverse("fulfillment:cancel", args=(context.fulfillment.pk,))

    invalid = client.post(url, {"expected_version": context.fulfillment.version})
    assert invalid.status_code == 302
    context.fulfillment.refresh_from_db()
    assert context.fulfillment.status != FulfillmentOrder.Status.CANCELLED

    stale = client.post(
        url,
        {"expected_version": context.fulfillment.version - 1, "reason": "Versión obsoleta"},
    )
    assert any("versión actual" in text for text in _message_texts(stale))

    accepted = client.post(
        url,
        {"expected_version": context.fulfillment.version, "reason": "Solicitud anulada"},
    )
    assert any("cancelado correctamente" in text for text in _message_texts(accepted))
    context.fulfillment.refresh_from_db()
    assert context.fulfillment.status == FulfillmentOrder.Status.CANCELLED

    repeated = client.post(url, {"expected_version": 1, "reason": "Repetición segura"})
    assert any("cancelado correctamente" in text for text in _message_texts(repeated))


def test_close_fulfillment_rejects_early(client, released_context):
    context = released_context
    client.force_login(context.manager)
    early_response = client.post(
        reverse("fulfillment:close", args=(context.fulfillment.pk,)),
        {"expected_version": context.fulfillment.version},
    )
    assert any("completamente entregado" in text for text in _message_texts(early_response))
    invalid = client.post(reverse("fulfillment:close", args=(context.fulfillment.pk,)), {})
    assert invalid.status_code == 302


def test_close_fulfillment_closes_delivered_and_is_idempotent(client, delivered_context):
    context = delivered_context
    client.force_login(context.manager)
    close_url = reverse("fulfillment:close", args=(context.fulfillment.pk,))
    closed = client.post(close_url, {"expected_version": context.fulfillment.version})
    assert any("cerrado correctamente" in text for text in _message_texts(closed))
    context.fulfillment.refresh_from_db()
    assert context.fulfillment.status == FulfillmentOrder.Status.CLOSED
    repeated = client.post(close_url, {"expected_version": 1})
    assert any("cerrado correctamente" in text for text in _message_texts(repeated))


@pytest.mark.parametrize(
    "view_name",
    (
        "fulfillment:new-picking-wave",
        "fulfillment:picking-assign",
        "fulfillment:picking-start",
        "fulfillment:picking-record",
        "fulfillment:picking-complete",
        "fulfillment:picking-verify",
        "fulfillment:picking-discrepancy",
        "fulfillment:picking-reopen",
        "fulfillment:package-create",
        "fulfillment:package-item-add",
        "fulfillment:package-seal",
        "fulfillment:package-reopen",
        "fulfillment:packing-complete",
        "fulfillment:cancel",
        "fulfillment:close",
    ),
)
def test_mutation_routes_do_not_accept_get(client, filled_package_context, view_name):
    context = filled_package_context
    client.force_login(context.actor)
    target_ids = {
        "fulfillment:new-picking-wave": (context.fulfillment.pk,),
        "fulfillment:picking-assign": (context.picking.pk,),
        "fulfillment:picking-start": (context.picking.pk,),
        "fulfillment:picking-record": (context.picking.pk,),
        "fulfillment:picking-complete": (context.picking.pk,),
        "fulfillment:picking-verify": (context.picking.pk,),
        "fulfillment:picking-discrepancy": (context.picking.pk,),
        "fulfillment:picking-reopen": (context.picking.pk,),
        "fulfillment:package-create": (context.fulfillment.pk,),
        "fulfillment:package-item-add": (context.package.pk,),
        "fulfillment:package-seal": (context.package.pk,),
        "fulfillment:package-reopen": (context.package.pk,),
        "fulfillment:packing-complete": (context.fulfillment.pk,),
        "fulfillment:cancel": (context.fulfillment.pk,),
        "fulfillment:close": (context.fulfillment.pk,),
    }
    response = client.get(reverse(view_name, args=target_ids[view_name]))
    assert response.status_code == 405
    assert set(response.headers["Allow"].split(", ")) == {"POST", "OPTIONS"}


def test_all_mutations_require_csrf(filled_package_context):
    context = filled_package_context
    item = context.package.items.get()
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(context.actor)
    cases = (
        (
            "fulfillment:release-to-warehouse",
            (context.request.pk,),
            {"expected_request_version": context.request.version},
        ),
        ("fulfillment:new-picking-wave", (context.fulfillment.pk,), {}),
        ("fulfillment:picking-assign", (context.picking.pk,), {"expected_version": 1}),
        ("fulfillment:picking-start", (context.picking.pk,), {"expected_version": 1}),
        ("fulfillment:picking-record", (context.picking.pk,), {"expected_version": 1}),
        ("fulfillment:picking-complete", (context.picking.pk,), {"expected_version": 1}),
        ("fulfillment:picking-verify", (context.picking.pk,), {"expected_version": 1}),
        ("fulfillment:picking-discrepancy", (context.picking.pk,), {"expected_version": 1}),
        ("fulfillment:picking-reopen", (context.picking.pk,), {"expected_version": 1}),
        ("fulfillment:package-create", (context.fulfillment.pk,), {"expected_version": 1}),
        ("fulfillment:package-item-add", (context.package.pk,), {"expected_version": 1}),
        (
            "fulfillment:package-item-remove",
            (context.package.pk, item.pk),
            {"expected_version": 1},
        ),
        ("fulfillment:package-seal", (context.package.pk,), {"expected_version": 1}),
        ("fulfillment:package-reopen", (context.package.pk,), {"expected_version": 1}),
        ("fulfillment:packing-complete", (context.fulfillment.pk,), {"expected_version": 1}),
        ("fulfillment:cancel", (context.fulfillment.pk,), {"expected_version": 1}),
        ("fulfillment:close", (context.fulfillment.pk,), {"expected_version": 1}),
    )
    for view_name, args, payload in cases:
        assert csrf_client.post(reverse(view_name, args=args), payload).status_code == 403
