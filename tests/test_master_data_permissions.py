import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.urls import reverse

from apps.catalog.models import Product, ProductCategory, UnitOfMeasure
from apps.customers.models import Customer, CustomerAddress
from apps.users.constants import (
    AUDITOR_ROLE,
    QUALITY_ROLE,
    SALES_ADVISOR_ROLE,
    SALES_OPERATOR_ROLE,
    SYSTEM_ADMIN_ROLE,
    WAREHOUSE_MANAGER_ROLE,
    WAREHOUSE_OPERATOR_ROLE,
)

pytestmark = pytest.mark.django_db


def role_user(django_user_model, role_name, username):
    call_command("sync_roles", verbosity=0)
    user = django_user_model.objects.create_user(username=username)
    user.groups.add(Group.objects.get(name=role_name))
    return user


def assert_statuses(client, allowed, forbidden):
    for url_name in allowed:
        assert client.get(reverse(url_name)).status_code == 200, url_name
    for url_name in forbidden:
        assert client.get(reverse(url_name)).status_code == 403, url_name


def test_anonymous_user_is_redirected_from_master_data(client):
    for url_name in (
        "catalog:product-list",
        "customers:list",
        "warehouses:list",
        "audit:master-data-list",
    ):
        assert client.get(reverse(url_name)).status_code == 302


@pytest.mark.parametrize(
    ("role", "allowed", "forbidden"),
    [
        (
            SYSTEM_ADMIN_ROLE,
            (
                "catalog:product-create",
                "customers:create",
                "warehouses:create",
                "audit:master-data-list",
            ),
            (),
        ),
        (
            SALES_ADVISOR_ROLE,
            ("catalog:product-list", "customers:list"),
            ("catalog:product-create", "customers:create", "warehouses:list"),
        ),
        (
            SALES_OPERATOR_ROLE,
            ("catalog:product-list", "customers:create"),
            ("catalog:product-create", "warehouses:list"),
        ),
        (
            WAREHOUSE_OPERATOR_ROLE,
            ("catalog:product-list", "warehouses:list"),
            ("catalog:product-create", "warehouses:create", "customers:list"),
        ),
        (
            WAREHOUSE_MANAGER_ROLE,
            ("catalog:product-create", "warehouses:create"),
            ("customers:list",),
        ),
        (
            QUALITY_ROLE,
            ("catalog:product-list", "warehouses:list"),
            ("catalog:product-create", "warehouses:create", "customers:list"),
        ),
        (
            AUDITOR_ROLE,
            (
                "catalog:product-list",
                "customers:list",
                "warehouses:list",
                "audit:master-data-list",
            ),
            ("catalog:product-create", "customers:create", "warehouses:create"),
        ),
    ],
)
def test_role_access_matrix(client, django_user_model, role, allowed, forbidden):
    user = role_user(django_user_model, role, f"user-{role[:6]}")
    client.force_login(user)

    assert_statuses(client, allowed, forbidden)


def test_sales_advisor_only_sees_active_products_customers_and_addresses(client, django_user_model):
    advisor = role_user(django_user_model, SALES_ADVISOR_ROLE, "advisor-active-only")
    category = ProductCategory.objects.create(code="CAT", name="Categoría")
    unit = UnitOfMeasure.objects.create(code="UND", name="Unidad", symbol="und")
    active_product = Product.objects.create(
        code="ACTIVO",
        name="Producto activo",
        product_type=Product.ProductType.REAGENT,
        category=category,
        stock_uom=unit,
        tracking_mode=Product.TrackingMode.NONE,
    )
    inactive_product = Product.objects.create(
        code="INACTIVO",
        name="Producto inactivo",
        product_type=Product.ProductType.OTHER,
        category=category,
        stock_uom=unit,
        tracking_mode=Product.TrackingMode.NONE,
        is_active=False,
    )
    active_customer = Customer.objects.create(
        code="CLI-A",
        document_type=Customer.DocumentType.RUC,
        document_number="20123456789",
        legal_name="Cliente activo",
        customer_type=Customer.CustomerType.PRIVATE,
    )
    inactive_customer = Customer.objects.create(
        code="CLI-I",
        document_type=Customer.DocumentType.RUC,
        document_number="20987654321",
        legal_name="Cliente inactivo",
        customer_type=Customer.CustomerType.PRIVATE,
        is_active=False,
    )
    active_address = CustomerAddress.objects.create(
        customer=active_customer,
        label="Activa",
        address_type=CustomerAddress.AddressType.DELIVERY,
        address_line_1="Av. Uno",
        district="Lima",
        province="Lima",
        department="Lima",
    )
    CustomerAddress.objects.create(
        customer=active_customer,
        label="Inactiva",
        address_type=CustomerAddress.AddressType.DELIVERY,
        address_line_1="Av. Dos",
        district="Lima",
        province="Lima",
        department="Lima",
        is_active=False,
    )
    client.force_login(advisor)

    products = client.get(reverse("catalog:product-list")).context["products"]
    customers = client.get(reverse("customers:list")).context["customers"]
    detail = client.get(reverse("customers:detail", args=(active_customer.pk,)))

    assert list(products) == [active_product]
    assert list(customers) == [active_customer]
    assert list(detail.context["customer"].addresses.all()) == [active_address]
    assert (
        client.get(reverse("catalog:product-detail", args=(inactive_product.pk,))).status_code
        == 404
    )
    assert client.get(reverse("customers:detail", args=(inactive_customer.pk,))).status_code == 404
