import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.warehouses.models import Warehouse, WarehouseLocation
from apps.warehouses.services import set_warehouse_active

pytestmark = pytest.mark.django_db


@pytest.fixture
def warehouse():
    return Warehouse.objects.create(
        code="alm-01",
        name="Almacén general",
        warehouse_kind=Warehouse.WarehouseKind.GENERAL,
    )


def test_warehouse_code_is_normalized_and_case_insensitively_unique(warehouse):
    assert warehouse.code == "ALM-01"

    with pytest.raises(IntegrityError), transaction.atomic():
        Warehouse.objects.create(
            code="alm-01",
            name="Duplicado",
            warehouse_kind=Warehouse.WarehouseKind.OTHER,
        )


def test_warehouse_responsible_user_must_be_active(django_user_model):
    inactive = django_user_model.objects.create_user(username="inactive", is_active=False)
    warehouse = Warehouse(
        code="ALM",
        name="Almacén",
        warehouse_kind=Warehouse.WarehouseKind.GENERAL,
        responsible_user=inactive,
    )

    with pytest.raises(ValidationError):
        warehouse.full_clean()


def test_location_code_is_unique_per_warehouse_case_insensitively(warehouse):
    WarehouseLocation.objects.create(warehouse=warehouse, code="a-01")

    with pytest.raises(IntegrityError), transaction.atomic():
        WarehouseLocation.objects.create(warehouse=warehouse, code="A-01")


def test_same_location_code_can_exist_in_different_warehouses(warehouse):
    other = Warehouse.objects.create(
        code="ALM-02",
        name="Otro",
        warehouse_kind=Warehouse.WarehouseKind.OTHER,
    )

    first = WarehouseLocation.objects.create(warehouse=warehouse, code="A-01")
    second = WarehouseLocation.objects.create(warehouse=other, code="a-01")

    assert first.code == second.code == "A-01"


def test_active_location_requires_active_warehouse(warehouse):
    warehouse.is_active = False
    warehouse.save()
    location = WarehouseLocation(warehouse=warehouse, code="A-01")

    with pytest.raises(ValidationError):
        location.full_clean()


def test_warehouse_cannot_be_deactivated_while_locations_are_active(warehouse, django_user_model):
    actor = django_user_model.objects.create_user(username="warehouse-actor")
    location = WarehouseLocation.objects.create(warehouse=warehouse, code="A-01")

    with pytest.raises(ValidationError, match="ubicaciones activas"):
        set_warehouse_active(pk=warehouse.pk, active=False, actor=actor)

    location.is_active = False
    location.save()
    set_warehouse_active(pk=warehouse.pk, active=False, actor=actor)
    warehouse.refresh_from_db()
    assert warehouse.is_active is False


def test_warehouse_models_have_no_quantity_fields():
    fields = {
        field.name for model in (Warehouse, WarehouseLocation) for field in model._meta.get_fields()
    }

    assert fields.isdisjoint({"quantity", "stock", "balance", "reserved", "cost", "price"})


def test_operational_warehouse_kinds_are_available():
    values = {value for value, _label in Warehouse.WarehouseKind.choices}

    assert {"QUARANTINE", "OBSERVED", "EXPIRED", "COLD_CHAIN"}.issubset(values)
