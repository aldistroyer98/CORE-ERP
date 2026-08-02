import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command

from apps.users.constants import (
    AUDITOR_ROLE,
    FULFILLMENT_ALL_PERMISSIONS,
    FULFILLMENT_AUDIT_PERMISSION,
    FULFILLMENT_PACKAGE_PERMISSION,
    FULFILLMENT_PICK_PERMISSION,
    FULFILLMENT_VIEW_PERMISSION,
    QUALITY_ROLE,
    SALES_ADVISOR_ROLE,
    SALES_OPERATOR_ROLE,
    SHIPPING_ALL_PERMISSIONS,
    SHIPPING_CREATE_PERMISSION,
    SHIPPING_DISPATCH_PERMISSION,
    SHIPPING_VIEW_PERMISSION,
    SYSTEM_ADMIN_ROLE,
    WAREHOUSE_ACCESS_MANAGE_PERMISSION,
    WAREHOUSE_MANAGER_ROLE,
    WAREHOUSE_OPERATOR_ROLE,
)

pytestmark = pytest.mark.django_db


def role_permissions(role: str) -> set[str]:
    return {
        f"{app_label}.{codename}"
        for app_label, codename in Group.objects.get(name=role).permissions.values_list(
            "content_type__app_label", "codename"
        )
    }


def test_core8_role_matrix_grants_only_expected_operational_capabilities():
    call_command("sync_roles", verbosity=0)
    admin = role_permissions(SYSTEM_ADMIN_ROLE)
    advisor = role_permissions(SALES_ADVISOR_ROLE)
    sales = role_permissions(SALES_OPERATOR_ROLE)
    operator = role_permissions(WAREHOUSE_OPERATOR_ROLE)
    manager = role_permissions(WAREHOUSE_MANAGER_ROLE)
    quality = role_permissions(QUALITY_ROLE)
    auditor = role_permissions(AUDITOR_ROLE)

    assert set(FULFILLMENT_ALL_PERMISSIONS).issubset(admin)
    assert set(SHIPPING_ALL_PERMISSIONS).issubset(admin)
    assert WAREHOUSE_ACCESS_MANAGE_PERMISSION in admin

    for commercial_role in (advisor, sales):
        assert {FULFILLMENT_VIEW_PERMISSION, SHIPPING_VIEW_PERMISSION}.issubset(commercial_role)
        assert (
            not set(FULFILLMENT_ALL_PERMISSIONS).difference({FULFILLMENT_VIEW_PERMISSION})
            & commercial_role
        )
        assert (
            not set(SHIPPING_ALL_PERMISSIONS).difference({SHIPPING_VIEW_PERMISSION})
            & commercial_role
        )

    assert {
        FULFILLMENT_VIEW_PERMISSION,
        FULFILLMENT_PICK_PERMISSION,
        FULFILLMENT_PACKAGE_PERMISSION,
        SHIPPING_VIEW_PERMISSION,
        SHIPPING_CREATE_PERMISSION,
    }.issubset(operator)
    assert SHIPPING_DISPATCH_PERMISSION not in operator
    assert "shipping.allow_partial_dispatch" not in operator
    assert "fulfillment.verify_picking" not in operator
    assert "fulfillment.allow_partial_fulfillment" not in operator
    assert WAREHOUSE_ACCESS_MANAGE_PERMISSION not in operator

    assert set(FULFILLMENT_ALL_PERMISSIONS).issubset(manager)
    assert set(SHIPPING_ALL_PERMISSIONS).issubset(manager)
    assert WAREHOUSE_ACCESS_MANAGE_PERMISSION not in manager

    assert {FULFILLMENT_VIEW_PERMISSION, SHIPPING_VIEW_PERMISSION}.issubset(quality)
    assert not set(FULFILLMENT_ALL_PERMISSIONS).difference({FULFILLMENT_VIEW_PERMISSION}) & quality
    assert not set(SHIPPING_ALL_PERMISSIONS).difference({SHIPPING_VIEW_PERMISSION}) & quality

    assert {
        FULFILLMENT_VIEW_PERMISSION,
        FULFILLMENT_AUDIT_PERMISSION,
        SHIPPING_VIEW_PERMISSION,
    }.issubset(auditor)
    assert (
        not set(FULFILLMENT_ALL_PERMISSIONS).difference(
            {FULFILLMENT_VIEW_PERMISSION, FULFILLMENT_AUDIT_PERMISSION}
        )
        & auditor
    )
    assert not set(SHIPPING_ALL_PERMISSIONS).difference({SHIPPING_VIEW_PERMISSION}) & auditor
