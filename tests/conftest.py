from datetime import timedelta
from decimal import Decimal

import pytest

from apps.catalog.models import Product, ProductCategory, UnitOfMeasure
from apps.inventory.models import StockMovement, StockMovementLine
from apps.traceability.models import Batch, SerialNumber
from apps.warehouses.models import Warehouse, WarehouseLocation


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
def inventory_warehouse():
    return Warehouse.objects.create(
        code="INV-WH-1", name="Almacén inventario", warehouse_kind=Warehouse.WarehouseKind.GENERAL
    )


@pytest.fixture
def inventory_location(inventory_warehouse):
    return WarehouseLocation.objects.create(
        warehouse=inventory_warehouse, code="A-01", name="Ubicación A"
    )


@pytest.fixture
def second_inventory_warehouse():
    return Warehouse.objects.create(
        code="INV-WH-2", name="Segundo almacén", warehouse_kind=Warehouse.WarehouseKind.GENERAL
    )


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
