from datetime import timedelta
from decimal import Decimal

import pytest

from apps.catalog.models import Product, ProductCategory, UnitOfMeasure
from apps.customers.models import Customer, CustomerAddress, CustomerContact
from apps.inventory.models import StockMovement, StockMovementLine
from apps.traceability.models import Batch, SerialNumber
from apps.users.constants import (
    AUDITOR_ROLE,
    QUALITY_ROLE,
    SALES_ADVISOR_ROLE,
    SALES_OPERATOR_ROLE,
    SYSTEM_ADMIN_ROLE,
    WAREHOUSE_MANAGER_ROLE,
    WAREHOUSE_OPERATOR_ROLE,
)
from apps.users.roles import sync_canonical_roles
from apps.warehouses.models import Warehouse, WarehouseLocation, WarehouseUserAccess


def _grant_order_warehouse_accesses(request, warehouse):
    if "order_users" not in request.fixturenames:
        return
    users = request.getfixturevalue("order_users")
    for key, level in (
        ("warehouse_operator", WarehouseUserAccess.AccessLevel.OPERATE),
        ("warehouse_manager", WarehouseUserAccess.AccessLevel.MANAGE),
        ("quality", WarehouseUserAccess.AccessLevel.OPERATE),
    ):
        access = WarehouseUserAccess(
            user=users[key],
            warehouse=warehouse,
            access_level=level,
            created_by=users["admin"],
            updated_by=users["admin"],
        )
        access.full_clean()
        access._warehouse_access_service_write = True
        access.save()


@pytest.fixture
def inventory_actor(django_user_model):
    return django_user_model.objects.create_superuser(
        username="inventory-admin", email="inventory@example.invalid", password="TestPass!2468"
    )


@pytest.fixture
def inventory_category():
    return ProductCategory.objects.create(code="INV", name="Inventario")


@pytest.fixture
def inventory_uom():
    return UnitOfMeasure.objects.create(
        code="UNI", name="Unidad inventario", symbol="uni", allows_decimal=False
    )


@pytest.fixture
def inventory_product(inventory_category, inventory_uom):
    return Product.objects.create(
        code="INV-001",
        name="Producto inventariable",
        product_type=Product.ProductType.CONSUMABLE,
        category=inventory_category,
        stock_uom=inventory_uom,
        tracking_mode=Product.TrackingMode.NONE,
    )


@pytest.fixture
def batch_product(inventory_category, inventory_uom):
    return Product.objects.create(
        code="BAT-001",
        name="Producto por lote",
        product_type=Product.ProductType.CONSUMABLE,
        category=inventory_category,
        stock_uom=inventory_uom,
        tracking_mode=Product.TrackingMode.BATCH,
        requires_expiry_control=True,
        requires_quality_inspection=True,
    )


@pytest.fixture
def serial_product(inventory_category, inventory_uom):
    return Product.objects.create(
        code="SER-001",
        name="Equipo serializado",
        product_type=Product.ProductType.MEDICAL_EQUIPMENT,
        category=inventory_category,
        stock_uom=inventory_uom,
        tracking_mode=Product.TrackingMode.SERIAL,
        requires_quality_inspection=True,
    )


@pytest.fixture
def active_batch(batch_product):
    from django.utils import timezone

    return Batch.objects.create(
        product=batch_product,
        code="LOT-001",
        manufacturing_date=timezone.localdate() - timedelta(days=365),
        expiry_date=timezone.localdate() + timedelta(days=365),
    )


@pytest.fixture
def active_serial(serial_product):
    return SerialNumber.objects.create(product=serial_product, serial_number="SN-001")


@pytest.fixture
def inventory_warehouse(request):
    warehouse = Warehouse.objects.create(
        code="INV-WH-1",
        name="Almacén inventario",
        warehouse_kind=Warehouse.WarehouseKind.GENERAL,
        allows_commercial_reservations=True,
    )
    _grant_order_warehouse_accesses(request, warehouse)
    return warehouse


@pytest.fixture
def inventory_location(inventory_warehouse):
    return WarehouseLocation.objects.create(
        warehouse=inventory_warehouse, code="A-01", name="Ubicación A"
    )


@pytest.fixture
def second_inventory_warehouse(request):
    warehouse = Warehouse.objects.create(
        code="INV-WH-2",
        name="Segundo almacén",
        warehouse_kind=Warehouse.WarehouseKind.GENERAL,
        allows_commercial_reservations=True,
    )
    _grant_order_warehouse_accesses(request, warehouse)
    return warehouse


@pytest.fixture
def second_inventory_location(second_inventory_warehouse):
    return WarehouseLocation.objects.create(
        warehouse=second_inventory_warehouse, code="B-01", name="Ubicación B"
    )


@pytest.fixture
def movement_factory(inventory_actor, inventory_product):
    def factory(
        movement_type,
        *,
        quantity=Decimal("10"),
        source_warehouse=None,
        source_location=None,
        destination_warehouse=None,
        destination_location=None,
        reason="",
        product=None,
        line_number=1,
    ):
        movement = StockMovement.objects.create(
            movement_type=movement_type,
            reason=reason,
            created_by=inventory_actor,
            updated_by=inventory_actor,
        )
        StockMovementLine.objects.create(
            movement=movement,
            line_number=line_number,
            product=product or inventory_product,
            quantity=quantity,
            source_warehouse=source_warehouse,
            source_location=source_location,
            destination_warehouse=destination_warehouse,
            destination_location=destination_location,
        )
        return movement

    return factory


@pytest.fixture
def order_roles(db):
    sync_canonical_roles()


@pytest.fixture
def order_users(django_user_model, order_roles):
    from django.contrib.auth.models import Group

    users = {}
    for key, role in (
        ("admin", SYSTEM_ADMIN_ROLE),
        ("advisor", SALES_ADVISOR_ROLE),
        ("other_advisor", SALES_ADVISOR_ROLE),
        ("operator", SALES_OPERATOR_ROLE),
        ("other_operator", SALES_OPERATOR_ROLE),
        ("warehouse_operator", WAREHOUSE_OPERATOR_ROLE),
        ("warehouse_manager", WAREHOUSE_MANAGER_ROLE),
        ("quality", QUALITY_ROLE),
        ("auditor", AUDITOR_ROLE),
    ):
        user = django_user_model.objects.create_user(
            username=f"order-{key}",
            email=f"{key}@example.invalid",
            password="TestPass!2468",
        )
        user.groups.add(Group.objects.get(name=role))
        users[key] = user
    return users


@pytest.fixture
def order_customer():
    customer = Customer.objects.create(
        code="CUST-TEST-01",
        document_type=Customer.DocumentType.OTHER,
        document_number="TEST-00001",
        legal_name="Cliente de Prueba Uno",
        customer_type=Customer.CustomerType.PRIVATE,
    )
    address = CustomerAddress.objects.create(
        customer=customer,
        label="Sede de prueba",
        address_type=CustomerAddress.AddressType.DELIVERY,
        address_line_1="Avenida de Prueba 100",
        district="Distrito de Prueba",
        province="Provincia de Prueba",
        department="Departamento de Prueba",
        contact_name="Contacto de Prueba",
        contact_phone="000-000-000",
        is_primary_delivery=True,
    )
    contact = CustomerContact.objects.create(
        customer=customer,
        first_name="Nombre",
        last_name="Prueba",
        email="contacto@example.invalid",
        is_primary=True,
    )
    return customer, address, contact


@pytest.fixture
def order_request_factory(order_users, order_customer, inventory_product):
    from django.utils import timezone

    from apps.orders.services import create_commercial_request

    def factory(*, actor=None, advisor=None, product=None, quantity=Decimal("5")):
        customer, address, contact = order_customer
        return create_commercial_request(
            actor=actor or order_users["advisor"],
            cleaned_data={
                "customer": customer,
                "delivery_address": address,
                "customer_contact": contact,
                "sales_advisor": advisor or order_users["advisor"],
                "priority": "NORMAL",
                "requested_delivery_date": timezone.localdate() + timedelta(days=5),
                "internal_notes": "Nota de prueba",
                "delivery_instructions": "Entrega de prueba",
            },
            line_data=[
                {
                    "product": product or inventory_product,
                    "requested_quantity": quantity,
                    "notes": "Línea de prueba",
                }
            ],
        )

    return factory
