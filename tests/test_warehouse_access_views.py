from dataclasses import dataclass

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.test import Client
from django.urls import resolve, reverse

from apps.warehouses.forms import WarehouseForm, WarehouseLocationForm
from apps.warehouses.models import Warehouse, WarehouseLocation, WarehouseUserAccess
from apps.warehouses.policies import (
    require_warehouse_access,
    user_can_manage_warehouse,
    user_can_operate_warehouse,
    user_can_view_warehouse,
    visible_warehouses,
)
from apps.warehouses.services import (
    create_warehouse_user_access,
    deactivate_user_warehouse_accesses,
    deactivate_warehouse_accesses,
    set_warehouse_user_access_active,
)

pytestmark = pytest.mark.django_db


@dataclass
class AccessViewContext:
    admin: object
    target: object
    other_user: object
    inactive_user: object
    superuser: object
    warehouse: Warehouse
    second_warehouse: Warehouse
    inactive_warehouse: Warehouse


@pytest.fixture
def access_view_context(django_user_model, order_users):
    admin = order_users["admin"]
    admin.first_name = "Alicia"
    admin.last_name = "Administradora"
    admin.save(update_fields=("first_name", "last_name"))
    target = django_user_model.objects.create_user(
        username="acl-view-target",
        email="acl-view-target@example.invalid",
        first_name="Teresa",
        last_name="Operadora",
        password="TestPass!2468",
    )
    other_user = django_user_model.objects.create_user(
        username="acl-view-other",
        email="acl-view-other@example.invalid",
        first_name="Óscar",
        last_name="Alterno",
        password="TestPass!2468",
    )
    inactive_user = django_user_model.objects.create_user(
        username="acl-view-inactive",
        email="acl-view-inactive@example.invalid",
        is_active=False,
        password="TestPass!2468",
    )
    superuser = django_user_model.objects.create_superuser(
        username="acl-view-superuser",
        email="acl-view-superuser@example.invalid",
        password="TestPass!2468",
    )
    warehouse = Warehouse.objects.create(
        code="ACL-CENTRAL",
        name="Almacén Central ACL",
        warehouse_kind=Warehouse.WarehouseKind.GENERAL,
        responsible_user=admin,
    )
    second_warehouse = Warehouse.objects.create(
        code="ACL-FRIO",
        name="Cadena fría ACL",
        warehouse_kind=Warehouse.WarehouseKind.COLD_CHAIN,
        responsible_user=other_user,
    )
    inactive_warehouse = Warehouse.objects.create(
        code="ACL-INACTIVO",
        name="Almacén inactivo ACL",
        warehouse_kind=Warehouse.WarehouseKind.OTHER,
        is_active=False,
    )
    return AccessViewContext(
        admin=admin,
        target=target,
        other_user=other_user,
        inactive_user=inactive_user,
        superuser=superuser,
        warehouse=warehouse,
        second_warehouse=second_warehouse,
        inactive_warehouse=inactive_warehouse,
    )


def _create_access(
    context: AccessViewContext,
    *,
    user=None,
    warehouse=None,
    level=WarehouseUserAccess.AccessLevel.VIEW,
) -> WarehouseUserAccess:
    return create_warehouse_user_access(
        actor=context.admin,
        user_id=(user or context.target).pk,
        warehouse_id=(warehouse or context.warehouse).pk,
        access_level=level,
    )


def _messages(response) -> list[str]:
    return [str(message) for message in response.wsgi_request._messages]


def _context_objects(response, name: str) -> list:
    return list(response.context[name])


def test_access_named_routes_are_stable(access_view_context):
    context = access_view_context
    access = _create_access(context)
    expected = {
        "warehouses:access": (
            (context.warehouse.pk,),
            f"/warehouses/{context.warehouse.pk}/access/",
        ),
        "warehouses:user-access": (
            (context.target.pk,),
            f"/users/{context.target.pk}/warehouses/",
        ),
        "warehouses:access-change": (
            (access.pk,),
            f"/warehouse-access/{access.pk}/change/",
        ),
        "warehouses:access-activate": (
            (access.pk,),
            f"/warehouse-access/{access.pk}/activate/",
        ),
        "warehouses:access-deactivate": (
            (access.pk,),
            f"/warehouse-access/{access.pk}/deactivate/",
        ),
    }
    for view_name, (args, path) in expected.items():
        assert reverse(view_name, args=args) == path
        assert resolve(path).view_name == view_name


def test_access_pages_require_auth_permission_and_valid_targets(
    client,
    access_view_context,
):
    context = access_view_context
    warehouse_url = reverse("warehouses:access", args=(context.warehouse.pk,))
    user_url = reverse("warehouses:user-access", args=(context.target.pk,))
    assert client.get(warehouse_url).status_code == 302
    assert client.get(user_url).status_code == 302

    client.force_login(context.target)
    assert client.get(warehouse_url).status_code == 403
    assert client.get(user_url).status_code == 403

    client.force_login(context.admin)
    assert client.get(warehouse_url).status_code == 200
    assert client.get(user_url).status_code == 200
    assert client.get(reverse("warehouses:access", args=(999999,))).status_code == 404
    assert client.get(reverse("warehouses:user-access", args=(999999,))).status_code == 404
    assert (
        client.get(reverse("warehouses:user-access", args=(context.superuser.pk,))).status_code
        == 404
    )


def test_access_pages_render_ordered_history_and_filtered_create_forms(
    client,
    access_view_context,
):
    context = access_view_context
    first = _create_access(context, user=context.target, level="OPERATE")
    second = _create_access(context, user=context.other_user, level="MANAGE")
    client.force_login(context.admin)

    warehouse_page = client.get(reverse("warehouses:access", args=(context.warehouse.pk,)))
    assert warehouse_page.status_code == 200
    assert _context_objects(warehouse_page, "accesses") == [second, first]
    warehouse_users = warehouse_page.context["form"].fields["user"].queryset
    assert context.target not in warehouse_users
    assert context.other_user not in warehouse_users
    assert context.inactive_user not in warehouse_users
    assert context.superuser in warehouse_users
    assert str(first.version).encode() in warehouse_page.content

    user_page = client.get(reverse("warehouses:user-access", args=(context.target.pk,)))
    assert user_page.status_code == 200
    assert _context_objects(user_page, "accesses") == [first]
    warehouses = user_page.context["form"].fields["warehouse"].queryset
    assert context.warehouse not in warehouses
    assert context.second_warehouse in warehouses
    assert context.inactive_warehouse not in warehouses
    assert str(first.version).encode() in user_page.content


def test_warehouse_list_filters_search_kind_responsible_and_active(
    client,
    access_view_context,
):
    context = access_view_context
    client.force_login(context.admin)
    url = reverse("warehouses:list")

    assert _context_objects(client.get(url, {"q": "CENTRAL"}), "warehouses") == [context.warehouse]
    assert _context_objects(client.get(url, {"q": "Alicia"}), "warehouses") == [context.warehouse]
    assert _context_objects(
        client.get(url, {"warehouse_kind": Warehouse.WarehouseKind.COLD_CHAIN}),
        "warehouses",
    ) == [context.second_warehouse]
    assert _context_objects(client.get(url, {"responsible": "Óscar"}), "warehouses") == [
        context.second_warehouse
    ]
    assert _context_objects(client.get(url, {"active": "false"}), "warehouses") == [
        context.inactive_warehouse
    ]
    assert set(_context_objects(client.get(url, {"active": "invalid"}), "warehouses")) == {
        context.warehouse,
        context.second_warehouse,
        context.inactive_warehouse,
    }
    response = client.get(url, {"q": "ACL", "active": "true"})
    assert response.context["filters"]["q"] == "ACL"
    assert response.context["warehouse_kinds"] == Warehouse.WarehouseKind.choices


def test_warehouse_and_location_forms_preserve_responsible_and_defaults(
    access_view_context,
):
    context = access_view_context
    context.target.is_active = False
    context.target.save(update_fields=("is_active",))
    context.warehouse.responsible_user = context.target
    context.warehouse.save(update_fields=("responsible_user",))
    update_form = WarehouseForm(instance=context.warehouse)
    assert context.target in update_form.fields["responsible_user"].queryset
    assert update_form.fields["reservation_priority"].initial == 100

    create_form = WarehouseForm(
        data={
            "code": "ACL-FORM",
            "name": "Formulario ACL",
            "warehouse_kind": Warehouse.WarehouseKind.GENERAL,
            "description": "",
            "address": "",
            "responsible_user": context.other_user.pk,
            "allows_commercial_reservations": "",
            "reservation_priority": "",
        }
    )
    assert create_form.is_valid(), create_form.errors
    assert create_form.cleaned_data["reservation_priority"] == 100
    assert context.target not in create_form.fields["responsible_user"].queryset

    location_form = WarehouseLocationForm(
        data={
            "code": "A-01",
            "name": "Ubicación uno",
            "aisle": "A",
            "rack": "01",
            "shelf": "1",
            "bin": "01",
            "description": "Prueba",
        }
    )
    assert location_form.is_valid(), location_form.errors


def test_warehouse_and_location_http_lifecycle_covers_integrity_and_parent_scope(
    client,
    access_view_context,
):
    context = access_view_context
    client.force_login(context.admin)
    create_url = reverse("warehouses:create")
    assert client.get(create_url).status_code == 200
    created = client.post(
        create_url,
        {
            "code": "ACL-HTTP",
            "name": "Almacén HTTP",
            "warehouse_kind": Warehouse.WarehouseKind.GENERAL,
            "description": "Creado por ruta real",
            "address": "Avenida de prueba 100",
            "responsible_user": context.target.pk,
            "allows_commercial_reservations": "on",
            "reservation_priority": "",
        },
    )
    assert created.status_code == 302
    warehouse = Warehouse.objects.get(code="ACL-HTTP")
    assert warehouse.reservation_priority == 100
    assert warehouse.created_by == context.admin

    edit_url = reverse("warehouses:edit", args=(warehouse.pk,))
    assert client.get(edit_url).status_code == 200
    edited = client.post(
        edit_url,
        {
            "code": "ACL-HTTP",
            "name": "Almacén HTTP actualizado",
            "warehouse_kind": Warehouse.WarehouseKind.GENERAL,
            "description": "Actualizado por ruta real",
            "address": "Avenida de prueba 101",
            "responsible_user": context.other_user.pk,
            "allows_commercial_reservations": "on",
            "reservation_priority": 25,
        },
    )
    assert edited.status_code == 302
    warehouse.refresh_from_db()
    assert warehouse.name == "Almacén HTTP actualizado"
    assert warehouse.responsible_user == context.other_user
    assert warehouse.reservation_priority == 25
    assert client.get(reverse("warehouses:detail", args=(warehouse.pk,))).status_code == 200

    location_create_url = reverse("warehouses:location-create", args=(warehouse.pk,))
    location_page = client.get(location_create_url)
    assert location_page.status_code == 200
    assert location_page.context["parent_object"] == warehouse
    assert location_page.context["back_url"] == reverse("warehouses:detail", args=(warehouse.pk,))
    location_created = client.post(
        location_create_url,
        {
            "code": "A-01",
            "name": "Ubicación inicial",
            "aisle": "A",
            "rack": "01",
            "shelf": "01",
            "bin": "01",
            "description": "Creada por HTTP",
        },
    )
    assert location_created.status_code == 302
    assert location_created.url == reverse("warehouses:detail", args=(warehouse.pk,))
    location = WarehouseLocation.objects.get(warehouse=warehouse)
    assert location.created_by == context.admin

    assert (
        client.get(
            reverse(
                "warehouses:location-edit",
                args=(context.second_warehouse.pk, location.pk),
            )
        ).status_code
        == 404
    )
    location_edit_url = reverse(
        "warehouses:location-edit",
        args=(warehouse.pk, location.pk),
    )
    assert client.get(location_edit_url).status_code == 200
    location_edited = client.post(
        location_edit_url,
        {
            "code": "A-01",
            "name": "Ubicación actualizada",
            "aisle": "A",
            "rack": "02",
            "shelf": "03",
            "bin": "04",
            "description": "Actualizada por HTTP",
        },
    )
    assert location_edited.status_code == 302
    location.refresh_from_db()
    assert location.name == "Ubicación actualizada"
    assert location.rack == "02"

    warehouse_deactivate_url = reverse("warehouses:deactivate", args=(warehouse.pk,))
    integrity_rejection = client.post(warehouse_deactivate_url)
    warehouse.refresh_from_db()
    assert integrity_rejection.status_code == 302
    assert warehouse.is_active
    assert any("Desactiva primero" in text for text in _messages(integrity_rejection))

    location_deactivate_url = reverse(
        "warehouses:location-deactivate",
        args=(warehouse.pk, location.pk),
    )
    assert client.post(location_deactivate_url).status_code == 302
    location.refresh_from_db()
    assert not location.is_active
    assert client.post(warehouse_deactivate_url).status_code == 302
    warehouse.refresh_from_db()
    assert not warehouse.is_active

    assert client.post(reverse("warehouses:activate", args=(warehouse.pk,))).status_code == 302
    warehouse.refresh_from_db()
    assert warehouse.is_active
    assert (
        client.post(
            reverse("warehouses:location-activate", args=(warehouse.pk, location.pk))
        ).status_code
        == 302
    )
    location.refresh_from_db()
    assert location.is_active


def test_scoped_manager_can_mutate_only_managed_warehouse(
    client,
    access_view_context,
    order_users,
):
    context = access_view_context
    manager = order_users["warehouse_manager"]
    _create_access(context, user=manager, warehouse=context.warehouse, level="MANAGE")
    client.force_login(manager)

    assert client.get(reverse("warehouses:edit", args=(context.warehouse.pk,))).status_code == 200
    assert (
        client.get(reverse("warehouses:edit", args=(context.second_warehouse.pk,))).status_code
        == 404
    )
    assert (
        client.get(reverse("warehouses:location-create", args=(context.warehouse.pk,))).status_code
        == 200
    )
    assert (
        client.get(
            reverse("warehouses:location-create", args=(context.second_warehouse.pk,))
        ).status_code
        == 404
    )


def test_create_access_from_warehouse_valid_invalid_duplicate_and_service_error(
    client,
    access_view_context,
):
    context = access_view_context
    client.force_login(context.admin)
    url = reverse("warehouses:access", args=(context.warehouse.pk,))

    invalid = client.post(url, {"user": "", "access_level": "INVALID"})
    assert invalid.status_code == 200
    assert invalid.context["form"].errors
    assert not WarehouseUserAccess.objects.exists()

    accepted = client.post(
        url,
        {"user": context.target.pk, "access_level": WarehouseUserAccess.AccessLevel.OPERATE},
    )
    access = WarehouseUserAccess.objects.get()
    assert accepted.status_code == 302
    assert accepted.url == url
    assert access.access_level == WarehouseUserAccess.AccessLevel.OPERATE
    assert access.version == 1
    assert access.created_by == context.admin
    assert any("creado correctamente" in text for text in _messages(accepted))

    duplicate = client.post(
        url,
        {"user": context.target.pk, "access_level": WarehouseUserAccess.AccessLevel.MANAGE},
    )
    assert duplicate.status_code == 200
    assert duplicate.context["form"].errors["user"]
    assert WarehouseUserAccess.objects.count() == 1

    inactive_url = reverse("warehouses:access", args=(context.inactive_warehouse.pk,))
    rejected = client.post(
        inactive_url,
        {"user": context.other_user.pk, "access_level": WarehouseUserAccess.AccessLevel.VIEW},
    )
    assert rejected.status_code == 200
    assert rejected.context["form"].non_field_errors()
    assert not WarehouseUserAccess.objects.filter(warehouse=context.inactive_warehouse).exists()


def test_create_access_from_user_valid_invalid_and_inactive_principal_error(
    client,
    access_view_context,
):
    context = access_view_context
    client.force_login(context.admin)
    url = reverse("warehouses:user-access", args=(context.target.pk,))

    invalid = client.post(url, {"warehouse": "", "access_level": "INVALID"})
    assert invalid.status_code == 200
    assert invalid.context["form"].errors

    accepted = client.post(
        url,
        {
            "warehouse": context.second_warehouse.pk,
            "access_level": WarehouseUserAccess.AccessLevel.MANAGE,
        },
    )
    access = WarehouseUserAccess.objects.get()
    assert accepted.status_code == 302
    assert accepted.url == url
    assert access.user == context.target
    assert access.warehouse == context.second_warehouse

    inactive_url = reverse("warehouses:user-access", args=(context.inactive_user.pk,))
    rejected = client.post(
        inactive_url,
        {
            "warehouse": context.warehouse.pk,
            "access_level": WarehouseUserAccess.AccessLevel.VIEW,
        },
    )
    assert rejected.status_code == 200
    assert rejected.context["form"].non_field_errors()
    assert not WarehouseUserAccess.objects.filter(user=context.inactive_user).exists()


def test_change_access_invalid_same_level_success_stale_and_inactive(
    client,
    access_view_context,
):
    context = access_view_context
    access = _create_access(context, level="VIEW")
    client.force_login(context.admin)
    url = reverse("warehouses:access-change", args=(access.pk,))
    warehouse_url = reverse("warehouses:access", args=(context.warehouse.pk,))
    user_url = reverse("warehouses:user-access", args=(context.target.pk,))

    invalid = client.post(
        url,
        {"access_level": "INVALID", "expected_version": "", "return_to": "user"},
    )
    assert invalid.status_code == 302
    assert invalid.url == user_url
    assert any("no son válidos" in text for text in _messages(invalid))

    same = client.post(
        url,
        {"access_level": "VIEW", "expected_version": 1, "return_to": "warehouse"},
    )
    access.refresh_from_db()
    assert same.url == warehouse_url
    assert access.version == 1
    assert any("actualizado correctamente" in text for text in _messages(same))

    changed = client.post(
        url,
        {"access_level": "MANAGE", "expected_version": 1, "return_to": "user"},
    )
    access.refresh_from_db()
    assert changed.url == user_url
    assert access.access_level == WarehouseUserAccess.AccessLevel.MANAGE
    assert access.version == 2

    stale = client.post(
        url,
        {"access_level": "OPERATE", "expected_version": 1, "return_to": "warehouse"},
    )
    assert stale.url == warehouse_url
    assert any("modificado por otro usuario" in text for text in _messages(stale))
    access.refresh_from_db()
    assert access.version == 2

    set_warehouse_user_access_active(
        actor=context.admin,
        access_id=access.pk,
        active=False,
        expected_version=2,
    )
    inactive_change = client.post(
        url,
        {"access_level": "OPERATE", "expected_version": 3, "return_to": "user"},
    )
    assert inactive_change.url == user_url
    assert any("Reactiva" in text for text in _messages(inactive_change))


def test_deactivate_and_activate_access_invalid_stale_success_and_idempotency(
    client,
    access_view_context,
):
    context = access_view_context
    access = _create_access(context, level="OPERATE")
    client.force_login(context.admin)
    deactivate_url = reverse("warehouses:access-deactivate", args=(access.pk,))
    activate_url = reverse("warehouses:access-activate", args=(access.pk,))
    warehouse_url = reverse("warehouses:access", args=(context.warehouse.pk,))
    user_url = reverse("warehouses:user-access", args=(context.target.pk,))

    invalid = client.post(deactivate_url, {"return_to": "user"})
    assert invalid.url == user_url
    assert any("versión" in text for text in _messages(invalid))

    deactivated = client.post(
        deactivate_url,
        {"expected_version": 1, "return_to": "warehouse"},
    )
    access.refresh_from_db()
    assert deactivated.url == warehouse_url
    assert not access.is_active
    assert access.version == 2
    assert any("desactivado correctamente" in text for text in _messages(deactivated))

    repeated = client.post(
        deactivate_url,
        {"expected_version": 2, "return_to": "user"},
    )
    access.refresh_from_db()
    assert repeated.url == user_url
    assert access.version == 2

    stale = client.post(
        activate_url,
        {"expected_version": 1, "return_to": "warehouse"},
    )
    assert any("modificado por otro usuario" in text for text in _messages(stale))
    assert stale.url == warehouse_url

    activated = client.post(
        activate_url,
        {"expected_version": 2, "return_to": "user"},
    )
    access.refresh_from_db()
    assert activated.url == user_url
    assert access.is_active
    assert access.version == 3
    assert any("reactivado correctamente" in text for text in _messages(activated))

    repeated_activation = client.post(
        activate_url,
        {"expected_version": 3, "return_to": "warehouse"},
    )
    access.refresh_from_db()
    assert repeated_activation.url == warehouse_url
    assert access.version == 3


@pytest.mark.parametrize("principal", ("user", "warehouse"))
def test_reactivation_rejects_inactive_principals(
    client,
    access_view_context,
    principal,
):
    context = access_view_context
    access = _create_access(context)
    access = set_warehouse_user_access_active(
        actor=context.admin,
        access_id=access.pk,
        active=False,
        expected_version=1,
    )
    if principal == "user":
        context.target.is_active = False
        context.target.save(update_fields=("is_active",))
    else:
        context.warehouse.is_active = False
        context.warehouse.save(update_fields=("is_active",))
    client.force_login(context.admin)

    response = client.post(
        reverse("warehouses:access-activate", args=(access.pk,)),
        {"expected_version": access.version, "return_to": "warehouse"},
    )
    assert response.status_code == 302
    assert any(
        expected in text for text in _messages(response) for expected in ("usuario", "almacén")
    )
    access.refresh_from_db()
    assert not access.is_active
    assert access.version == 2


@pytest.mark.parametrize(
    "view_name",
    (
        "warehouses:access-change",
        "warehouses:access-activate",
        "warehouses:access-deactivate",
    ),
)
def test_access_mutation_actions_are_post_only(
    client,
    access_view_context,
    view_name,
):
    context = access_view_context
    access = _create_access(context)
    client.force_login(context.admin)
    response = client.get(reverse(view_name, args=(access.pk,)))
    assert response.status_code == 405
    assert set(response.headers["Allow"].split(", ")) == {"POST", "OPTIONS"}


def test_missing_access_ids_return_404_for_every_action(client, access_view_context):
    context = access_view_context
    client.force_login(context.admin)
    for view_name in (
        "warehouses:access-change",
        "warehouses:access-activate",
        "warehouses:access-deactivate",
    ):
        assert client.post(reverse(view_name, args=(999999,)), {}).status_code == 404


def test_every_access_mutation_requires_csrf(access_view_context):
    context = access_view_context
    access = _create_access(context)
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(context.admin)
    cases = (
        (
            "warehouses:access",
            (context.second_warehouse.pk,),
            {"user": context.target.pk, "access_level": "VIEW"},
        ),
        (
            "warehouses:user-access",
            (context.other_user.pk,),
            {"warehouse": context.second_warehouse.pk, "access_level": "VIEW"},
        ),
        (
            "warehouses:access-change",
            (access.pk,),
            {"access_level": "MANAGE", "expected_version": 1, "return_to": "warehouse"},
        ),
        (
            "warehouses:access-deactivate",
            (access.pk,),
            {"expected_version": 1, "return_to": "warehouse"},
        ),
        (
            "warehouses:access-activate",
            (access.pk,),
            {"expected_version": 1, "return_to": "warehouse"},
        ),
    )
    for view_name, args, payload in cases:
        assert csrf_client.post(reverse(view_name, args=args), payload).status_code == 403


def test_access_service_rejects_invalid_administrators_levels_and_duplicates(
    access_view_context,
):
    context = access_view_context
    with pytest.raises(PermissionDenied, match="usuario activo"):
        create_warehouse_user_access(
            actor=None,
            user_id=context.target.pk,
            warehouse_id=context.warehouse.pk,
            access_level="VIEW",
        )
    with pytest.raises(PermissionDenied, match="gestionar accesos"):
        create_warehouse_user_access(
            actor=context.target,
            user_id=context.other_user.pk,
            warehouse_id=context.warehouse.pk,
            access_level="VIEW",
        )
    with pytest.raises(ValidationError) as exc:
        create_warehouse_user_access(
            actor=context.admin,
            user_id=context.target.pk,
            warehouse_id=context.warehouse.pk,
            access_level="INVALID",
        )
    assert "access_level" in exc.value.message_dict

    _create_access(context)
    with pytest.raises(ValidationError, match="ya tiene"):
        _create_access(context, level="MANAGE")


def test_bulk_deactivation_services_preserve_history(access_view_context):
    context = access_view_context
    first = _create_access(context, user=context.target, warehouse=context.warehouse)
    second = _create_access(context, user=context.target, warehouse=context.second_warehouse)
    with transaction.atomic():
        changed = deactivate_user_warehouse_accesses(user=context.target, actor=context.admin)
    assert changed == (first.pk, second.pk)
    first.refresh_from_db()
    second.refresh_from_db()
    assert not first.is_active and not second.is_active
    assert first.version == second.version == 2

    other = _create_access(context, user=context.other_user, warehouse=context.warehouse)
    with transaction.atomic():
        changed = deactivate_warehouse_accesses(
            warehouse=context.warehouse,
            actor=context.admin,
        )
    assert changed == (other.pk,)
    other.refresh_from_db()
    assert not other.is_active
    assert WarehouseUserAccess.objects.filter(pk__in=(first.pk, second.pk, other.pk)).count() == 3


def test_policy_levels_global_readers_and_denials(access_view_context, order_users):
    context = access_view_context
    anonymous = AnonymousUser()
    assert not visible_warehouses(anonymous).exists()
    assert not user_can_view_warehouse(anonymous, context.warehouse)
    with pytest.raises(PermissionDenied, match="usuario activo"):
        require_warehouse_access(anonymous, context.warehouse, "VIEW")

    access = _create_access(context, level="OPERATE")
    assert user_can_view_warehouse(context.target, context.warehouse)
    assert user_can_operate_warehouse(context.target, context.warehouse.pk)
    assert not user_can_manage_warehouse(context.target, context.warehouse)
    assert list(visible_warehouses(context.target, minimum_level="OPERATE")) == [context.warehouse]
    assert not visible_warehouses(context.target, minimum_level="MANAGE").exists()
    require_warehouse_access(context.target, context.warehouse, "OPERATE")
    with pytest.raises(PermissionDenied, match="acceso suficiente"):
        require_warehouse_access(context.target, context.warehouse, "MANAGE")

    all_warehouses = {context.warehouse, context.second_warehouse, context.inactive_warehouse}
    assert set(visible_warehouses(context.admin)) == all_warehouses
    assert set(visible_warehouses(order_users["auditor"])) == all_warehouses
    assert set(visible_warehouses(order_users["advisor"])) == all_warehouses
    assert set(visible_warehouses(order_users["operator"])) == all_warehouses
    assert user_can_manage_warehouse(context.admin, context.inactive_warehouse)
    assert user_can_view_warehouse(order_users["auditor"], context.warehouse)
    assert not user_can_operate_warehouse(order_users["auditor"], context.warehouse)

    access = set_warehouse_user_access_active(
        actor=context.admin,
        access_id=access.pk,
        active=False,
        expected_version=access.version,
    )
    assert not user_can_view_warehouse(context.target, context.warehouse)
    context.target.is_active = False
    context.target.save(update_fields=("is_active",))
    assert not visible_warehouses(context.target).exists()
    with pytest.raises(PermissionDenied, match="usuario activo"):
        require_warehouse_access(context.target, context.warehouse, "VIEW")
    with pytest.raises(ValueError, match="no reconocido"):
        visible_warehouses(context.admin, minimum_level="INVALID").exists()
    assert not access.is_active


@pytest.mark.django_db(transaction=True)
def test_policy_locking_requires_transactions(access_view_context):
    context = access_view_context
    _create_access(context, level="OPERATE")
    with pytest.raises(RuntimeError, match="transacción"):
        list(visible_warehouses(context.target, minimum_level="OPERATE", lock=True))
    with pytest.raises(RuntimeError, match="transacción"):
        require_warehouse_access(context.target, context.warehouse, "OPERATE", lock=True)
    with transaction.atomic():
        assert list(visible_warehouses(context.target, minimum_level="OPERATE", lock=True)) == [
            context.warehouse
        ]
        require_warehouse_access(context.target, context.warehouse, "OPERATE", lock=True)
