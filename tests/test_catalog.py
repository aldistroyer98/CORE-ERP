from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.catalog.models import Brand, Product, ProductCategory, UnitOfMeasure

pytestmark = pytest.mark.django_db


@pytest.fixture
def category():
    return ProductCategory.objects.create(code="reactivos", name="Reactivos")


@pytest.fixture
def unit():
    return UnitOfMeasure.objects.create(code="und", name="Unidad", symbol="und")


def build_product(category, unit, **overrides):
    values = {
        "code": "prd-001",
        "name": "Reactivo de prueba",
        "product_type": Product.ProductType.REAGENT,
        "category": category,
        "stock_uom": unit,
        "tracking_mode": Product.TrackingMode.BATCH,
    }
    values.update(overrides)
    return Product(**values)


@pytest.mark.parametrize(
    "model,values",
    [
        (ProductCategory, {"code": " cat ", "name": "  Categoría   General "}),
        (Brand, {"code": " mar ", "name": "  Marca   Técnica "}),
        (UnitOfMeasure, {"code": " und ", "name": "  Unidad ", "symbol": " und "}),
    ],
)
def test_catalog_codes_and_names_are_normalized(model, values):
    instance = model.objects.create(**values)

    assert instance.code == instance.code.strip().upper()
    assert "  " not in instance.name


@pytest.mark.parametrize(
    "model,first,second",
    [
        (ProductCategory, {"code": "CAT", "name": "Uno"}, {"code": "cat", "name": "Dos"}),
        (Brand, {"code": "BR", "name": "Uno"}, {"code": "br", "name": "Dos"}),
        (
            UnitOfMeasure,
            {"code": "UND", "name": "Unidad", "symbol": "und"},
            {"code": "und", "name": "Otra", "symbol": "u"},
        ),
    ],
)
def test_catalog_codes_are_case_insensitively_unique(model, first, second):
    model.objects.create(**first)

    with pytest.raises(IntegrityError), transaction.atomic():
        model.objects.create(**second)


def test_category_rejects_self_parent_and_cycles():
    root = ProductCategory.objects.create(code="ROOT", name="Raíz")
    child = ProductCategory.objects.create(code="CHILD", name="Hija", parent=root)
    root.parent = root
    with pytest.raises(ValidationError, match="propio padre"):
        root.full_clean()

    root.parent = child
    with pytest.raises(ValidationError, match="circular"):
        root.full_clean()


@pytest.mark.parametrize("relation", ["category", "brand", "stock_uom"])
def test_product_rejects_inactive_relations(category, unit, relation):
    brand = Brand.objects.create(code="BR", name="Marca")
    product = build_product(category, unit, brand=brand)
    related = getattr(product, relation)
    related.is_active = False
    related.save()

    with pytest.raises(ValidationError):
        product.full_clean()


def test_product_normalizes_code_and_enforces_case_insensitive_unique(category, unit):
    first = build_product(category, unit, code=" prd-001 ")
    first.full_clean()
    first.save()

    assert first.code == "PRD-001"
    with pytest.raises(IntegrityError), transaction.atomic():
        build_product(category, unit, code="prd-001").save()


@pytest.mark.parametrize(
    "overrides,error_field",
    [
        (
            {"tracking_mode": Product.TrackingMode.SERIAL, "requires_expiry_control": True},
            "requires_expiry_control",
        ),
        ({"shelf_life_days": 0}, "shelf_life_days"),
        (
            {
                "minimum_storage_temperature_c": Decimal("8"),
                "maximum_storage_temperature_c": Decimal("2"),
            },
            "maximum_storage_temperature_c",
        ),
        ({"requires_cold_chain": True}, "requires_cold_chain"),
    ],
)
def test_product_business_rules_are_validated(category, unit, overrides, error_field):
    product = build_product(category, unit, **overrides)

    with pytest.raises(ValidationError) as exc_info:
        product.full_clean()

    assert error_field in exc_info.value.message_dict


def test_valid_cold_chain_batch_product(category, unit):
    product = build_product(
        category,
        unit,
        requires_expiry_control=True,
        requires_cold_chain=True,
        minimum_storage_temperature_c=Decimal("2"),
        maximum_storage_temperature_c=Decimal("8"),
        shelf_life_days=365,
    )

    product.full_clean()
    product.save()

    assert product.pk is not None


def test_product_has_no_inventory_or_financial_fields():
    field_names = {field.name for field in Product._meta.get_fields()}
    forbidden = {"quantity", "stock", "balance", "reserved", "cost", "price"}

    assert field_names.isdisjoint(forbidden)
