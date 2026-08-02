from io import StringIO

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command

from apps.catalog.models import ProductCategory, UnitOfMeasure
from apps.customers.models import Customer
from apps.users.constants import (
    AUDITOR_ROLE,
    SALES_ADVISOR_ROLE,
    SALES_OPERATOR_ROLE,
    SYSTEM_ADMIN_ROLE,
    WAREHOUSE_MANAGER_ROLE,
    WAREHOUSE_OPERATOR_ROLE,
)
from apps.warehouses.models import Warehouse

pytestmark = pytest.mark.django_db


def permission_names(group):
    return {
        f"{permission.content_type.app_label}.{permission.codename}"
        for permission in group.permissions.select_related("content_type")
    }


def test_seed_reference_data_is_idempotent_and_preserves_existing_changes():
    first_output = StringIO()
    second_output = StringIO()
    call_command("seed_reference_data", stdout=first_output)
    unit = UnitOfMeasure.objects.get(code="UND")
    unit.name = "Unidad personalizada"
    unit.save()

    call_command("seed_reference_data", stdout=second_output)

    assert UnitOfMeasure.objects.count() == 6
    assert ProductCategory.objects.count() == 7
    assert UnitOfMeasure.objects.get(code="UND").name == "Unidad personalizada"
    assert "Datos creados" in first_output.getvalue()
    assert "Datos conservados" in second_output.getvalue()
    assert not Customer.objects.exists()
    assert not Warehouse.objects.exists()


def test_sync_roles_assigns_qualified_master_data_permissions():
    call_command("sync_roles", verbosity=0)

    admin_permissions = permission_names(Group.objects.get(name=SYSTEM_ADMIN_ROLE))
    advisor_permissions = permission_names(Group.objects.get(name=SALES_ADVISOR_ROLE))
    commercial_permissions = permission_names(Group.objects.get(name=SALES_OPERATOR_ROLE))
    warehouse_permissions = permission_names(Group.objects.get(name=WAREHOUSE_OPERATOR_ROLE))
    manager_permissions = permission_names(Group.objects.get(name=WAREHOUSE_MANAGER_ROLE))
    auditor_permissions = permission_names(Group.objects.get(name=AUDITOR_ROLE))

    assert {
        "catalog.add_product",
        "customers.change_customer",
        "warehouses.change_warehouse",
        "audit.view_master_data_audit",
    }.issubset(admin_permissions)
    assert "catalog.view_product" in advisor_permissions
    assert "customers.view_customer" in advisor_permissions
    assert "catalog.change_product" not in advisor_permissions
    assert "customers.change_customer" in commercial_permissions
    assert "warehouses.view_warehouse" not in commercial_permissions
    assert "warehouses.view_warehouse" in warehouse_permissions
    assert "warehouses.change_warehouse" not in warehouse_permissions
    assert "catalog.change_product" in manager_permissions
    assert "warehouses.change_warehouse" in manager_permissions
    assert "customers.change_customer" not in manager_permissions
    assert "audit.view_master_data_audit" in auditor_permissions
    assert "catalog.add_product" not in auditor_permissions
