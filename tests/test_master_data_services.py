import json

import pytest
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.audit.admin import MasterDataAuditEventAdmin
from apps.audit.models import MasterDataAuditEvent
from apps.audit.services import record_master_data_event
from apps.catalog.forms import ProductCategoryForm
from apps.catalog.models import ProductCategory
from apps.catalog.services import save_category, set_category_active
from apps.customers.forms import CustomerAddressForm, CustomerContactForm
from apps.customers.models import Customer, CustomerAddress, CustomerContact
from apps.customers.services import (
    save_address,
    save_contact,
    set_address_active,
    set_contact_active,
    set_customer_active,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def actor(django_user_model):
    return django_user_model.objects.create_user(username="master-actor")


@pytest.fixture
def customer():
    return Customer.objects.create(
        code="CLI-001",
        document_type=Customer.DocumentType.RUC,
        document_number="20123456789",
        legal_name="Cliente de prueba",
        customer_type=Customer.CustomerType.PRIVATE,
    )


def test_master_service_tracks_actor_and_creation_update_activation_events(actor, rf):
    request = rf.post("/catalog/categories/new/")
    create_form = ProductCategoryForm({"code": " cat ", "name": "Categoría"})
    assert create_form.is_valid(), create_form.errors
    category = save_category(form=create_form, actor=actor, request=request)

    assert category.created_by == actor
    assert category.updated_by == actor
    assert category.code == "CAT"
    assert MasterDataAuditEvent.objects.filter(
        action=MasterDataAuditEvent.Action.CREATED,
        entity_type="catalog.ProductCategory",
        object_id=str(category.pk),
    ).exists()

    update_form = ProductCategoryForm(
        {"code": "CAT", "name": "Categoría actualizada"}, instance=category
    )
    assert update_form.is_valid(), update_form.errors
    save_category(form=update_form, actor=actor, request=request)
    set_category_active(pk=category.pk, active=False, actor=actor, request=request)

    category.refresh_from_db()
    actions = set(
        MasterDataAuditEvent.objects.filter(object_id=str(category.pk)).values_list(
            "action", flat=True
        )
    )
    assert category.is_active is False
    assert {"CREATED", "UPDATED", "DEACTIVATED"}.issubset(actions)


def test_switching_primary_contact_is_transactional_and_audited(actor, customer):
    first = CustomerContact.objects.create(
        customer=customer,
        first_name="Ana",
        last_name="Ramos",
        phone="999111222",
        is_primary=True,
    )
    form = CustomerContactForm(
        {
            "first_name": "Luis",
            "last_name": "Pérez",
            "mobile": "999333444",
            "is_primary": True,
        }
    )
    assert form.is_valid(), form.errors

    second = save_contact(form=form, customer=customer, actor=actor)

    first.refresh_from_db()
    assert first.is_primary is False
    assert second.is_primary is True
    assert MasterDataAuditEvent.objects.filter(
        action=MasterDataAuditEvent.Action.PRIMARY_CONTACT_CHANGED,
        object_id=str(customer.pk),
    ).exists()


def test_deactivating_primary_contact_preserves_record_and_audits_change(actor, customer):
    contact = CustomerContact.objects.create(
        customer=customer,
        first_name="Ana",
        last_name="Ramos",
        phone="999111222",
        is_primary=True,
    )

    set_contact_active(pk=contact.pk, active=False, actor=actor)

    contact.refresh_from_db()
    assert contact.is_active is False
    assert contact.is_primary is False
    assert CustomerContact.objects.filter(pk=contact.pk).exists()
    assert MasterDataAuditEvent.objects.filter(
        action=MasterDataAuditEvent.Action.PRIMARY_CONTACT_CHANGED
    ).exists()

    set_contact_active(pk=contact.pk, active=True, actor=actor)
    contact.refresh_from_db()
    assert contact.is_active is True
    assert contact.is_primary is False


def test_switching_primary_delivery_address_is_transactional_and_audited(actor, customer):
    first = CustomerAddress.objects.create(
        customer=customer,
        label="Principal",
        address_type=CustomerAddress.AddressType.DELIVERY,
        address_line_1="Av. Uno 123",
        district="Lima",
        province="Lima",
        department="Lima",
        is_primary_delivery=True,
    )
    form = CustomerAddressForm(
        {
            "label": "Sucursal",
            "address_type": CustomerAddress.AddressType.BOTH,
            "address_line_1": "Av. Dos 456",
            "district": "Lima",
            "province": "Lima",
            "department": "Lima",
            "country": "Perú",
            "is_primary_delivery": True,
        }
    )
    assert form.is_valid(), form.errors

    second = save_address(form=form, customer=customer, actor=actor)

    first.refresh_from_db()
    assert first.is_primary_delivery is False
    assert second.is_primary_delivery is True
    assert MasterDataAuditEvent.objects.filter(
        action=MasterDataAuditEvent.Action.PRIMARY_ADDRESS_CHANGED
    ).exists()


def test_customer_and_primary_address_activation_services_preserve_history(actor, customer):
    address = CustomerAddress.objects.create(
        customer=customer,
        label="Principal",
        address_type=CustomerAddress.AddressType.DELIVERY,
        address_line_1="Av. Uno 123",
        district="Lima",
        province="Lima",
        department="Lima",
        is_primary_delivery=True,
    )

    set_address_active(pk=address.pk, active=False, actor=actor)
    address.refresh_from_db()
    assert address.is_active is False
    assert address.is_primary_delivery is False
    assert CustomerAddress.objects.filter(pk=address.pk).exists()

    set_address_active(pk=address.pk, active=True, actor=actor)
    set_customer_active(pk=customer.pk, active=False, actor=actor)
    set_customer_active(pk=customer.pk, active=True, actor=actor)
    address.refresh_from_db()
    customer.refresh_from_db()
    assert address.is_active is True
    assert customer.is_active is True
    assert MasterDataAuditEvent.objects.filter(
        action=MasterDataAuditEvent.Action.PRIMARY_ADDRESS_CHANGED,
        object_id=str(customer.pk),
    ).exists()


def test_master_audit_sanitizes_secrets_and_is_immutable(actor):
    category = ProductCategory.objects.create(code="CAT", name="Categoría")
    event = record_master_data_event(
        MasterDataAuditEvent.Action.UPDATED,
        actor=actor,
        instance=category,
        changes={"name": "Seguro", "password": "never", "nested": {"api_token": "never"}},
        metadata={"cookie": "never", "source": "test"},
    )

    serialized = json.dumps({"changes": event.changes, "metadata": event.metadata}).lower()
    assert all(word not in serialized for word in ("password", "token", "cookie", "never"))
    event.object_repr = "Alterado"
    with pytest.raises(ValidationError, match="inmutables"):
        event.save()
    with pytest.raises(ValidationError, match="inmutables"):
        event.delete()
    with pytest.raises(ValidationError, match="inmutables"):
        MasterDataAuditEvent.objects.filter(pk=event.pk).update(object_repr="Alterado")
    with pytest.raises(ValidationError, match="inmutables"):
        MasterDataAuditEvent.objects.filter(pk=event.pk).delete()


def test_master_audit_database_failure_does_not_poison_parent_transaction(actor):
    category = ProductCategory.objects.create(code="CAT", name="Categoría")
    with transaction.atomic():
        event = record_master_data_event("X" * 100, actor=actor, instance=category)
        survivor = ProductCategory.objects.create(code="SURVIVOR", name="Superviviente")

    assert event is None
    assert survivor.pk is not None


def test_master_audit_admin_is_read_only(rf):
    model_admin = MasterDataAuditEventAdmin(MasterDataAuditEvent, admin.site)
    request = rf.get("/admin/audit/masterdataauditevent/")

    assert model_admin.has_add_permission(request) is False
    assert model_admin.has_change_permission(request) is False
    assert model_admin.has_delete_permission(request) is False
