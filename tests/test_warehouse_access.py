from unittest.mock import patch

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse

from apps.audit.models import FulfillmentAuditEvent
from apps.users.constants import (
    AUDITOR_ROLE,
    SALES_ADVISOR_ROLE,
    SYSTEM_ADMIN_ROLE,
    WAREHOUSE_MANAGER_ROLE,
    WAREHOUSE_OPERATOR_ROLE,
)
from apps.users.services import set_user_active
from apps.warehouses.admin import WarehouseUserAccessAdmin
from apps.warehouses.forms import UserWarehouseAccessCreateForm, WarehouseAccessCreateForm
from apps.warehouses.models import Warehouse, WarehouseUserAccess
from apps.warehouses.policies import (
    require_warehouse_access,
    user_can_manage_warehouse,
    user_can_operate_warehouse,
    user_can_view_warehouse,
    visible_warehouses,
)
from apps.warehouses.services import (
    WarehouseAccessConcurrencyError,
    create_warehouse_user_access,
    set_warehouse_active,
    set_warehouse_user_access_active,
    update_warehouse_user_access,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def access_roles():
    call_command("sync_roles", verbosity=0)


@pytest.fixture
def access_admin(django_user_model, access_roles):
    user = django_user_model.objects.create_user(username="access-admin", password="TestPass!2468")
    user.groups.add(Group.objects.get(name=SYSTEM_ADMIN_ROLE))
    return user


@pytest.fixture
def warehouse_user(django_user_model, access_roles):
    user = django_user_model.objects.create_user(
        username="warehouse-scope-user", password="TestPass!2468"
    )
    user.groups.add(Group.objects.get(name=WAREHOUSE_OPERATOR_ROLE))
    return user


@pytest.fixture
def access_warehouse():
    return Warehouse.objects.create(
        code="ACL-01",
        name="Almacén ACL",
        warehouse_kind=Warehouse.WarehouseKind.GENERAL,
    )


def raw_access(*, user, warehouse, level="VIEW", active=True, actor=None):
    access = WarehouseUserAccess(
        user=user,
        warehouse=warehouse,
        access_level=level,
        is_active=active,
        version=1,
        created_by=actor,
        updated_by=actor,
    )
    access.full_clean()
    access._warehouse_access_service_write = True
    access.save()
    return access


def test_access_model_protects_all_writes_and_history(warehouse_user, access_warehouse):
    direct = WarehouseUserAccess(
        user=warehouse_user,
        warehouse=access_warehouse,
        access_level=WarehouseUserAccess.AccessLevel.VIEW,
    )
    with pytest.raises(ValidationError, match="servicios"):
        direct.save()

    access = raw_access(user=warehouse_user, warehouse=access_warehouse)
    assert "ACL-01" in str(access)
    with pytest.raises(ValidationError, match="servicios"):
        WarehouseUserAccess.objects.filter(pk=access.pk).update(access_level="MANAGE")
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        WarehouseUserAccess.objects.filter(pk=access.pk).delete()
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        access.delete()


def test_access_constraints_and_principal_validation(
    django_user_model, warehouse_user, access_warehouse
):
    raw_access(user=warehouse_user, warehouse=access_warehouse)
    duplicate = WarehouseUserAccess(
        user=warehouse_user,
        warehouse=access_warehouse,
        access_level=WarehouseUserAccess.AccessLevel.MANAGE,
    )
    with pytest.raises(ValidationError):
        duplicate.full_clean()

    inactive_user = django_user_model.objects.create_user(username="inactive-acl", is_active=False)
    invalid_user = WarehouseUserAccess(
        user=inactive_user,
        warehouse=access_warehouse,
        access_level=WarehouseUserAccess.AccessLevel.VIEW,
        is_active=False,
    )
    with pytest.raises(ValidationError) as exc:
        invalid_user.full_clean()
    assert "user" in exc.value.message_dict

    inactive_warehouse = Warehouse.objects.create(
        code="ACL-OFF",
        name="Almacén inactivo",
        warehouse_kind=Warehouse.WarehouseKind.GENERAL,
        is_active=False,
    )
    invalid_warehouse = WarehouseUserAccess(
        user=warehouse_user,
        warehouse=inactive_warehouse,
        access_level=WarehouseUserAccess.AccessLevel.VIEW,
        is_active=False,
    )
    with pytest.raises(ValidationError) as exc:
        invalid_warehouse.full_clean()
    assert "warehouse" in exc.value.message_dict

    with pytest.raises(IntegrityError), transaction.atomic():
        WarehouseUserAccess.objects.service_update(access_level="INVALID")


def test_access_policy_hierarchy_and_global_exceptions(
    django_user_model, access_roles, access_warehouse
):
    second = Warehouse.objects.create(
        code="ACL-02", name="Segundo", warehouse_kind=Warehouse.WarehouseKind.GENERAL
    )
    users = {}
    for key, role in (
        ("viewer", WAREHOUSE_OPERATOR_ROLE),
        ("operator", WAREHOUSE_OPERATOR_ROLE),
        ("manager", WAREHOUSE_MANAGER_ROLE),
        ("auditor", AUDITOR_ROLE),
        ("sales", SALES_ADVISOR_ROLE),
        ("admin", SYSTEM_ADMIN_ROLE),
    ):
        users[key] = django_user_model.objects.create_user(username=f"acl-{key}")
        users[key].groups.add(Group.objects.get(name=role))
    raw_access(user=users["viewer"], warehouse=access_warehouse, level="VIEW")
    raw_access(user=users["operator"], warehouse=access_warehouse, level="OPERATE")
    raw_access(user=users["manager"], warehouse=access_warehouse, level="MANAGE")

    assert user_can_view_warehouse(users["viewer"], access_warehouse)
    assert not user_can_operate_warehouse(users["viewer"], access_warehouse)
    assert user_can_operate_warehouse(users["operator"], access_warehouse)
    assert not user_can_manage_warehouse(users["operator"], access_warehouse)
    assert user_can_manage_warehouse(users["manager"], access_warehouse)
    assert list(visible_warehouses(users["viewer"])) == [access_warehouse]
    assert set(visible_warehouses(users["auditor"])) == {access_warehouse, second}
    assert set(visible_warehouses(users["sales"])) == {access_warehouse, second}
    assert not user_can_operate_warehouse(users["auditor"], access_warehouse)
    assert not user_can_operate_warehouse(users["sales"], access_warehouse)
    assert user_can_manage_warehouse(users["admin"], second)

    require_warehouse_access(users["operator"], access_warehouse, "OPERATE")
    with pytest.raises(PermissionDenied):
        require_warehouse_access(users["viewer"], access_warehouse, "OPERATE")
    users["operator"].is_active = False
    users["operator"].save(update_fields=("is_active",))
    assert not user_can_view_warehouse(users["operator"], access_warehouse)


@pytest.mark.django_db(transaction=True)
def test_access_policy_lock_requires_atomic_transaction(warehouse_user, access_warehouse):
    raw_access(user=warehouse_user, warehouse=access_warehouse, level="OPERATE")
    with pytest.raises(RuntimeError, match="transacción"):
        require_warehouse_access(warehouse_user, access_warehouse, "OPERATE", lock=True)
    with transaction.atomic():
        require_warehouse_access(warehouse_user, access_warehouse, "OPERATE", lock=True)


def test_warehouse_querysets_and_ids_respect_access_scope(
    client, django_user_model, access_roles, access_warehouse
):
    manager = django_user_model.objects.create_user(username="scoped-warehouse-manager")
    manager.groups.add(Group.objects.get(name=WAREHOUSE_MANAGER_ROLE))
    other = Warehouse.objects.create(
        code="ACL-HIDDEN",
        name="No autorizado",
        warehouse_kind=Warehouse.WarehouseKind.GENERAL,
    )
    access = raw_access(
        user=manager,
        warehouse=access_warehouse,
        level=WarehouseUserAccess.AccessLevel.OPERATE,
    )
    client.force_login(manager)
    response = client.get(reverse("warehouses:list"))
    assert list(response.context["warehouses"]) == [access_warehouse]
    assert client.get(reverse("warehouses:detail", args=(access_warehouse.pk,))).status_code == 200
    assert client.get(reverse("warehouses:detail", args=(other.pk,))).status_code == 404
    assert client.get(reverse("warehouses:edit", args=(access_warehouse.pk,))).status_code == 404

    access.access_level = WarehouseUserAccess.AccessLevel.MANAGE
    access._warehouse_access_service_write = True
    access.save(update_fields=("access_level", "updated_at"))
    assert client.get(reverse("warehouses:edit", args=(access_warehouse.pk,))).status_code == 200


@patch("apps.audit.services.record_fulfillment_event", create=True)
def test_access_service_lifecycle_is_versioned_and_audited(
    record_event, access_admin, warehouse_user, access_warehouse
):
    access = create_warehouse_user_access(
        actor=access_admin,
        user_id=warehouse_user.pk,
        warehouse_id=access_warehouse.pk,
        access_level=WarehouseUserAccess.AccessLevel.OPERATE,
    )
    assert access.version == 1
    assert access.created_by == access_admin
    assert record_event.call_args.kwargs["event_type"] == "WAREHOUSE_ACCESS_GRANTED"
    assert record_event.call_args.kwargs["metadata"] == {
        "access_id": access.pk,
        "target_user_id": warehouse_user.pk,
        "old_level": None,
        "new_level": "OPERATE",
        "version": 1,
    }

    updated = update_warehouse_user_access(
        actor=access_admin,
        access_id=access.pk,
        access_level=WarehouseUserAccess.AccessLevel.MANAGE,
        expected_version=1,
    )
    assert updated.access_level == WarehouseUserAccess.AccessLevel.MANAGE
    assert updated.version == 2
    assert record_event.call_args.kwargs["event_type"] == "WAREHOUSE_ACCESS_CHANGED"

    with pytest.raises(WarehouseAccessConcurrencyError):
        update_warehouse_user_access(
            actor=access_admin,
            access_id=access.pk,
            access_level=WarehouseUserAccess.AccessLevel.VIEW,
            expected_version=1,
        )

    deactivated = set_warehouse_user_access_active(
        actor=access_admin, access_id=access.pk, active=False, expected_version=2
    )
    assert deactivated.is_active is False
    assert deactivated.version == 3
    assert record_event.call_args.kwargs["event_type"] == "WAREHOUSE_ACCESS_REVOKED"
    with pytest.raises(ValidationError, match="Reactiva"):
        update_warehouse_user_access(
            actor=access_admin,
            access_id=access.pk,
            access_level="VIEW",
            expected_version=3,
        )
    reactivated = set_warehouse_user_access_active(
        actor=access_admin, access_id=access.pk, active=True, expected_version=3
    )
    assert reactivated.is_active is True
    assert reactivated.version == 4
    assert record_event.call_args.kwargs["event_type"] == "WAREHOUSE_ACCESS_GRANTED"


def test_access_service_persists_sanitized_mandatory_audit(
    access_admin, warehouse_user, access_warehouse
):
    access = create_warehouse_user_access(
        actor=access_admin,
        user_id=warehouse_user.pk,
        warehouse_id=access_warehouse.pk,
        access_level=WarehouseUserAccess.AccessLevel.OPERATE,
    )
    event = FulfillmentAuditEvent.objects.get(
        event_type=FulfillmentAuditEvent.EventType.WAREHOUSE_ACCESS_GRANTED,
        warehouse=access_warehouse,
    )
    assert event.actor == access_admin
    assert event.metadata == {
        "access_id": access.pk,
        "target_user_id": warehouse_user.pk,
        "old_level": None,
        "new_level": "OPERATE",
        "version": 1,
    }


@patch("apps.audit.services.record_fulfillment_event", create=True)
def test_access_service_rejects_duplicates_inactive_principals_and_unauthorized_actor(
    record_event, django_user_model, access_admin, warehouse_user, access_warehouse
):
    create_warehouse_user_access(
        actor=access_admin,
        user_id=warehouse_user.pk,
        warehouse_id=access_warehouse.pk,
        access_level="VIEW",
    )
    with pytest.raises(ValidationError, match="ya tiene"):
        create_warehouse_user_access(
            actor=access_admin,
            user_id=warehouse_user.pk,
            warehouse_id=access_warehouse.pk,
            access_level="MANAGE",
        )
    unauthorized = django_user_model.objects.create_user(username="no-access-admin")
    with pytest.raises(PermissionDenied):
        create_warehouse_user_access(
            actor=unauthorized,
            user_id=warehouse_user.pk,
            warehouse_id=access_warehouse.pk,
            access_level="VIEW",
        )

    warehouse_user.is_active = False
    warehouse_user.save(update_fields=("is_active",))
    other = Warehouse.objects.create(
        code="ACL-03", name="Tercero", warehouse_kind=Warehouse.WarehouseKind.GENERAL
    )
    with pytest.raises(ValidationError):
        create_warehouse_user_access(
            actor=access_admin,
            user_id=warehouse_user.pk,
            warehouse_id=other.pk,
            access_level="VIEW",
        )


@patch(
    "apps.audit.services.record_fulfillment_event",
    side_effect=RuntimeError("audit"),
    create=True,
)
def test_required_audit_failure_rolls_back_access(
    record_event, access_admin, warehouse_user, access_warehouse
):
    with pytest.raises(RuntimeError, match="audit"):
        create_warehouse_user_access(
            actor=access_admin,
            user_id=warehouse_user.pk,
            warehouse_id=access_warehouse.pk,
            access_level="VIEW",
        )
    assert not WarehouseUserAccess.objects.filter(
        user=warehouse_user, warehouse=access_warehouse
    ).exists()


@patch("apps.audit.services.record_fulfillment_event", create=True)
def test_user_and_warehouse_deactivation_revoke_access_without_deleting_history(
    record_event, django_user_model, access_admin, warehouse_user, access_warehouse
):
    second_admin = django_user_model.objects.create_user(username="second-access-admin")
    second_admin.groups.add(Group.objects.get(name=SYSTEM_ADMIN_ROLE))
    access = create_warehouse_user_access(
        actor=access_admin,
        user_id=warehouse_user.pk,
        warehouse_id=access_warehouse.pk,
        access_level="OPERATE",
    )
    set_user_active(actor=access_admin, user_id=warehouse_user.pk, active=False)
    access.refresh_from_db()
    assert not access.is_active
    assert access.version == 2
    assert WarehouseUserAccess.objects.filter(pk=access.pk).exists()

    another_user = django_user_model.objects.create_user(username="warehouse-revoke-user")
    second_access = create_warehouse_user_access(
        actor=access_admin,
        user_id=another_user.pk,
        warehouse_id=access_warehouse.pk,
        access_level="VIEW",
    )
    set_warehouse_active(pk=access_warehouse.pk, active=False, actor=access_admin)
    second_access.refresh_from_db()
    access_warehouse.refresh_from_db()
    assert not second_access.is_active
    assert not access_warehouse.is_active
    assert record_event.call_args.kwargs["event_type"] == "WAREHOUSE_ACCESS_REVOKED"


def test_access_forms_exclude_inactive_and_already_assigned_principals(
    django_user_model, warehouse_user, access_warehouse
):
    other_user = django_user_model.objects.create_user(username="available-user")
    inactive_user = django_user_model.objects.create_user(username="form-inactive", is_active=False)
    raw_access(user=warehouse_user, warehouse=access_warehouse)
    form = WarehouseAccessCreateForm(warehouse=access_warehouse)
    assert list(form.fields["user"].queryset) == [other_user]
    assert inactive_user not in form.fields["user"].queryset

    other_warehouse = Warehouse.objects.create(
        code="ACL-FORM", name="Disponible", warehouse_kind=Warehouse.WarehouseKind.GENERAL
    )
    inactive_warehouse = Warehouse.objects.create(
        code="ACL-FORM-OFF",
        name="No disponible",
        warehouse_kind=Warehouse.WarehouseKind.GENERAL,
        is_active=False,
    )
    user_form = UserWarehouseAccessCreateForm(user=warehouse_user)
    assert list(user_form.fields["warehouse"].queryset) == [other_warehouse]
    assert inactive_warehouse not in user_form.fields["warehouse"].queryset


@patch("apps.audit.services.record_fulfillment_event", create=True)
def test_access_management_views_are_authorized_post_only_and_versioned(
    record_event, client, access_admin, warehouse_user, access_warehouse
):
    warehouse_url = reverse("warehouses:access", args=(access_warehouse.pk,))
    user_url = reverse("warehouses:user-access", args=(warehouse_user.pk,))
    assert client.get(warehouse_url).status_code == 302
    client.force_login(warehouse_user)
    assert client.get(warehouse_url).status_code == 403
    assert client.get(user_url).status_code == 403

    client.force_login(access_admin)
    assert client.get(warehouse_url).status_code == 200
    assert client.get(user_url).status_code == 200
    response = client.post(
        warehouse_url,
        {"user": warehouse_user.pk, "access_level": "OPERATE"},
    )
    assert response.status_code == 302
    access = WarehouseUserAccess.objects.get(user=warehouse_user, warehouse=access_warehouse)
    change_url = reverse("warehouses:access-change", args=(access.pk,))
    deactivate_url = reverse("warehouses:access-deactivate", args=(access.pk,))
    assert client.get(change_url).status_code == 405
    assert client.get(deactivate_url).status_code == 405
    response = client.post(
        change_url,
        {"access_level": "MANAGE", "expected_version": 1, "return_to": "user"},
    )
    assert response.status_code == 302
    assert response.url == user_url
    access.refresh_from_db()
    assert access.access_level == "MANAGE"
    response = client.post(
        deactivate_url,
        {"expected_version": access.version, "return_to": "warehouse"},
    )
    assert response.status_code == 302
    access.refresh_from_db()
    assert not access.is_active


def test_access_mutations_require_csrf(access_admin, warehouse_user, access_warehouse):
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(access_admin)
    response = csrf_client.post(
        reverse("warehouses:access", args=(access_warehouse.pk,)),
        {"user": warehouse_user.pk, "access_level": "VIEW"},
    )
    assert response.status_code == 403


def test_access_admin_is_strictly_read_only():
    model_admin = WarehouseUserAccessAdmin(WarehouseUserAccess, admin.site)
    assert model_admin.has_add_permission(None) is False
    assert model_admin.has_change_permission(None) is False
    assert model_admin.has_delete_permission(None) is False


def test_role_sync_assigns_access_management_only_to_system_admin(access_roles):
    assert (
        Group.objects.get(name=SYSTEM_ADMIN_ROLE)
        .permissions.filter(
            content_type__app_label="warehouses", codename="manage_warehouse_access"
        )
        .exists()
    )
    for role in (WAREHOUSE_MANAGER_ROLE, WAREHOUSE_OPERATOR_ROLE, AUDITOR_ROLE):
        assert (
            not Group.objects.get(name=role)
            .permissions.filter(
                content_type__app_label="warehouses", codename="manage_warehouse_access"
            )
            .exists()
        )
