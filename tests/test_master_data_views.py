import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import MasterDataAuditEvent
from apps.catalog.models import Brand, Product, ProductCategory, UnitOfMeasure
from apps.customers.models import Customer, CustomerAddress, CustomerContact
from apps.users.constants import SYSTEM_ADMIN_ROLE
from apps.warehouses.models import Warehouse, WarehouseLocation

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin_user(django_user_model):
    call_command("sync_roles", verbosity=0)
    user = django_user_model.objects.create_user(username="master-admin")
    user.groups.add(Group.objects.get(name=SYSTEM_ADMIN_ROLE))
    return user


def customer_payload(**overrides):
    values = {
        "code": "CLI-001",
        "document_type": Customer.DocumentType.RUC,
        "document_number": "20123456789",
        "legal_name": "Cliente de Prueba S.A.C.",
        "trade_name": "Cliente prueba",
        "customer_type": Customer.CustomerType.PRIVATE,
        "phone": "014445555",
        "email": "CONTACTO@EXAMPLE.COM",
        "notes": "",
    }
    values.update(overrides)
    return values


def test_catalog_create_filter_detail_and_deactivate_flow(client, admin_user):
    client.force_login(admin_user)
    category_response = client.post(
        reverse("catalog:category-create"),
        {"code": " reactivos ", "name": "Reactivos"},
    )
    unit_response = client.post(
        reverse("catalog:unit-create"),
        {"code": "UND", "name": "Unidad", "symbol": "und"},
    )
    assert category_response.status_code == 302
    assert unit_response.status_code == 302
    category = ProductCategory.objects.get(code="REACTIVOS")
    unit = UnitOfMeasure.objects.get(code="UND")
    assert (
        client.get(reverse("catalog:category-list"), {"q": "REACT", "active": "true"}).status_code
        == 200
    )
    assert (
        client.post(
            reverse("catalog:category-edit", args=(category.pk,)),
            {"code": "REACTIVOS", "name": "Reactivos medicos"},
        ).status_code
        == 302
    )

    product_response = client.post(
        reverse("catalog:product-create"),
        {
            "code": "PRD-001",
            "manufacturer_code": "FAB-1",
            "name": "Reactivo diagnóstico",
            "description": "",
            "product_type": Product.ProductType.REAGENT,
            "category": category.pk,
            "brand": "",
            "stock_uom": unit.pk,
            "tracking_mode": Product.TrackingMode.BATCH,
            "requires_expiry_control": "on",
            "requires_cold_chain": "",
            "minimum_storage_temperature_c": "",
            "maximum_storage_temperature_c": "",
            "shelf_life_days": "365",
            "regulatory_registration": "",
        },
    )
    assert product_response.status_code == 302
    product = Product.objects.get(code="PRD-001")
    edit_payload = {
        "code": "PRD-001",
        "manufacturer_code": "FAB-1",
        "name": "Reactivo actualizado",
        "description": "",
        "product_type": Product.ProductType.REAGENT,
        "category": category.pk,
        "brand": "",
        "stock_uom": unit.pk,
        "tracking_mode": Product.TrackingMode.BATCH,
        "requires_expiry_control": "on",
        "requires_cold_chain": "",
        "minimum_storage_temperature_c": "",
        "maximum_storage_temperature_c": "",
        "shelf_life_days": "365",
        "regulatory_registration": "",
    }
    assert (
        client.post(reverse("catalog:product-edit", args=(product.pk,)), edit_payload).status_code
        == 302
    )
    product.refresh_from_db()
    assert client.get(reverse("catalog:product-detail", args=(product.pk,))).status_code == 200
    filtered = client.get(reverse("catalog:product-list"), {"q": "actualizado"})
    assert list(filtered.context["products"]) == [product]
    assert client.get(reverse("catalog:product-deactivate", args=(product.pk,))).status_code == 405
    assert client.post(reverse("catalog:product-deactivate", args=(product.pk,))).status_code == 302
    product.refresh_from_db()
    assert product.is_active is False
    assert MasterDataAuditEvent.objects.filter(
        action=MasterDataAuditEvent.Action.DEACTIVATED,
        entity_type="catalog.Product",
    ).exists()


def test_brand_and_unit_crud_and_activation_views(client, admin_user):
    client.force_login(admin_user)
    assert (
        client.post(reverse("catalog:brand-create"), {"code": "ACME", "name": "Acme"}).status_code
        == 302
    )
    brand = Brand.objects.get(code="ACME")
    assert (
        client.get(reverse("catalog:brand-list"), {"q": "Acme", "active": "true"}).status_code
        == 200
    )
    assert (
        client.post(
            reverse("catalog:brand-edit", args=(brand.pk,)),
            {"code": "ACME", "name": "Acme Medical"},
        ).status_code
        == 302
    )
    assert client.post(reverse("catalog:brand-deactivate", args=(brand.pk,))).status_code == 302
    assert client.post(reverse("catalog:brand-activate", args=(brand.pk,))).status_code == 302

    assert (
        client.post(
            reverse("catalog:unit-create"),
            {"code": "CAJ", "name": "Caja", "symbol": "caj"},
        ).status_code
        == 302
    )
    unit = UnitOfMeasure.objects.get(code="CAJ")
    assert (
        client.get(reverse("catalog:unit-list"), {"q": "Caja", "active": "true"}).status_code == 200
    )
    assert (
        client.post(
            reverse("catalog:unit-edit", args=(unit.pk,)),
            {"code": "CAJ", "name": "Caja grande", "symbol": "caj"},
        ).status_code
        == 302
    )
    assert client.post(reverse("catalog:unit-deactivate", args=(unit.pk,))).status_code == 302
    assert client.post(reverse("catalog:unit-activate", args=(unit.pk,))).status_code == 302


def test_customer_nested_records_enforce_parent_and_preserve_on_deactivation(client, admin_user):
    client.force_login(admin_user)
    assert client.post(reverse("customers:create"), customer_payload()).status_code == 302
    customer = Customer.objects.get(code="CLI-001")
    assert (
        client.get(
            reverse("customers:list"),
            {"q": "Prueba", "customer_type": Customer.CustomerType.PRIVATE, "active": "true"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            reverse("customers:edit", args=(customer.pk,)),
            customer_payload(legal_name="Cliente actualizado S.A.C."),
        ).status_code
        == 302
    )
    contact_response = client.post(
        reverse("customers:contact-create", args=(customer.pk,)),
        {
            "first_name": "Ana",
            "last_name": "Ramos",
            "job_title": "Compras",
            "email": "ana@example.com",
            "phone": "",
            "mobile": "",
            "is_primary": "on",
        },
    )
    address_response = client.post(
        reverse("customers:address-create", args=(customer.pk,)),
        {
            "label": "Sede principal",
            "address_type": CustomerAddress.AddressType.DELIVERY,
            "address_line_1": "Av. Prueba 123",
            "address_line_2": "",
            "district": "Lima",
            "province": "Lima",
            "department": "Lima",
            "postal_code": "",
            "country": "Perú",
            "reference": "",
            "contact_name": "",
            "contact_phone": "",
            "latitude": "",
            "longitude": "",
            "is_primary_delivery": "on",
        },
    )
    assert contact_response.status_code == 302
    assert address_response.status_code == 302
    contact = CustomerContact.objects.get(customer=customer)
    address = CustomerAddress.objects.get(customer=customer)
    other = Customer.objects.create(
        code="CLI-002",
        document_type=Customer.DocumentType.RUC,
        document_number="20999999999",
        legal_name="Otro cliente",
        customer_type=Customer.CustomerType.OTHER,
    )

    assert (
        client.get(reverse("customers:contact-edit", args=(other.pk, contact.pk))).status_code
        == 404
    )
    assert (
        client.get(reverse("customers:address-edit", args=(other.pk, address.pk))).status_code
        == 404
    )
    assert (
        client.post(
            reverse("customers:contact-deactivate", args=(customer.pk, contact.pk))
        ).status_code
        == 302
    )
    contact.refresh_from_db()
    assert contact.is_active is False
    assert CustomerContact.objects.filter(pk=contact.pk).exists()
    assert client.get(reverse("customers:detail", args=(customer.pk,))).status_code == 200
    assert (
        client.post(
            reverse("customers:address-deactivate", args=(customer.pk, address.pk))
        ).status_code
        == 302
    )
    assert (
        client.post(
            reverse("customers:address-activate", args=(customer.pk, address.pk))
        ).status_code
        == 302
    )
    assert (
        client.post(
            reverse("customers:contact-activate", args=(customer.pk, contact.pk))
        ).status_code
        == 302
    )


def test_warehouse_and_location_flow_rejects_cross_parent_access(client, admin_user):
    client.force_login(admin_user)
    response = client.post(
        reverse("warehouses:create"),
        {
            "code": "ALM-01",
            "name": "Almacén general",
            "warehouse_kind": Warehouse.WarehouseKind.GENERAL,
            "description": "",
            "address": "",
            "responsible_user": "",
        },
    )
    assert response.status_code == 302
    warehouse = Warehouse.objects.get(code="ALM-01")
    assert (
        client.get(
            reverse("warehouses:list"),
            {
                "q": "general",
                "warehouse_kind": Warehouse.WarehouseKind.GENERAL,
                "active": "true",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            reverse("warehouses:edit", args=(warehouse.pk,)),
            {
                "code": "ALM-01",
                "name": "Almacen principal",
                "warehouse_kind": Warehouse.WarehouseKind.GENERAL,
                "description": "Actualizado",
                "address": "",
                "responsible_user": "",
            },
        ).status_code
        == 302
    )
    location_response = client.post(
        reverse("warehouses:location-create", args=(warehouse.pk,)),
        {
            "code": "A-01",
            "name": "Pasillo A",
            "aisle": "A",
            "rack": "01",
            "shelf": "01",
            "bin": "01",
            "description": "",
        },
    )
    assert location_response.status_code == 302
    location = WarehouseLocation.objects.get(warehouse=warehouse)
    other = Warehouse.objects.create(
        code="ALM-02",
        name="Otro",
        warehouse_kind=Warehouse.WarehouseKind.OTHER,
    )

    assert (
        client.get(reverse("warehouses:location-edit", args=(other.pk, location.pk))).status_code
        == 404
    )
    location_edit_url = reverse("warehouses:location-edit", args=(warehouse.pk, location.pk))
    assert client.get(location_edit_url).status_code == 200
    assert (
        client.post(
            location_edit_url,
            {
                "code": "A-01",
                "name": "Pasillo actualizado",
                "aisle": "A",
                "rack": "01",
                "shelf": "02",
                "bin": "01",
                "description": "",
            },
        ).status_code
        == 302
    )
    assert (
        client.post(
            reverse("warehouses:location-deactivate", args=(warehouse.pk, location.pk))
        ).status_code
        == 302
    )
    assert (
        client.post(
            reverse("warehouses:location-activate", args=(warehouse.pk, location.pk))
        ).status_code
        == 302
    )
    assert client.get(reverse("warehouses:detail", args=(warehouse.pk,))).status_code == 200


def test_master_audit_filters(client, admin_user):
    client.force_login(admin_user)
    category = ProductCategory.objects.create(code="AUD", name="Auditable")
    event = MasterDataAuditEvent.objects.create(
        action=MasterDataAuditEvent.Action.CREATED,
        entity_type="catalog.ProductCategory",
        object_id=str(category.pk),
        object_repr=str(category),
        actor=admin_user,
    )
    today = timezone.localdate().isoformat()

    response = client.get(
        reverse("audit:master-data-list"),
        {
            "action": event.action,
            "entity": "ProductCategory",
            "actor": admin_user.username,
            "date_from": today,
            "date_to": today,
        },
    )

    assert response.status_code == 200
    assert list(response.context["events"]) == [event]


def test_state_changes_require_csrf(client, admin_user):
    category = ProductCategory.objects.create(code="CAT", name="Categoría")
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(admin_user)

    response = csrf_client.post(reverse("catalog:category-deactivate", args=(category.pk,)))

    assert response.status_code == 403
    category.refresh_from_db()
    assert category.is_active is True


def test_no_master_data_delete_routes_exist():
    modules = (
        __import__("apps.catalog.urls", fromlist=["urlpatterns"]),
        __import__("apps.customers.urls", fromlist=["urlpatterns"]),
        __import__("apps.warehouses.urls", fromlist=["urlpatterns"]),
    )
    route_names = {pattern.name for module in modules for pattern in module.urlpatterns}

    assert not {name for name in route_names if name and "delete" in name}
