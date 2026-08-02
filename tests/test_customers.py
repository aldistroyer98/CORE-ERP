from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.customers.models import Customer, CustomerAddress, CustomerContact

pytestmark = pytest.mark.django_db


def make_customer(**overrides):
    values = {
        "code": "CLI-001",
        "document_type": Customer.DocumentType.RUC,
        "document_number": "20123456789",
        "legal_name": "Cliente de Prueba S.A.C.",
        "customer_type": Customer.CustomerType.PRIVATE,
    }
    values.update(overrides)
    return Customer(**values)


@pytest.fixture
def customer():
    instance = make_customer(email="CONTACTO@EXAMPLE.COM")
    instance.full_clean()
    instance.save()
    return instance


@pytest.mark.parametrize(
    "document_type,document_number",
    [(Customer.DocumentType.RUC, "123"), (Customer.DocumentType.DNI, "1234567")],
)
def test_peruvian_documents_require_exact_length(document_type, document_number):
    customer = make_customer(document_type=document_type, document_number=document_number)

    with pytest.raises(ValidationError):
        customer.full_clean()


def test_customer_document_is_unique_per_type_and_email_is_normalized(customer):
    assert customer.email == "contacto@example.com"
    duplicate = make_customer(code="CLI-002")
    with pytest.raises(ValidationError):
        duplicate.full_clean()


def test_customer_code_is_case_insensitively_unique(customer):
    with pytest.raises(IntegrityError), transaction.atomic():
        make_customer(code="cli-001", document_number="20999999999").save()


def test_contact_requires_at_least_one_communication_channel(customer):
    contact = CustomerContact(customer=customer, first_name="Ana", last_name="Ramos")

    with pytest.raises(ValidationError, match="correo, teléfono o celular"):
        contact.full_clean()


def test_only_one_active_primary_contact_per_customer(customer):
    CustomerContact.objects.create(
        customer=customer,
        first_name="Ana",
        last_name="Ramos",
        phone="999111222",
        is_primary=True,
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        CustomerContact.objects.create(
            customer=customer,
            first_name="Luis",
            last_name="Pérez",
            mobile="999333444",
            is_primary=True,
        )


def test_inactive_contact_cannot_be_primary(customer):
    contact = CustomerContact(
        customer=customer,
        first_name="Ana",
        last_name="Ramos",
        phone="999111222",
        is_active=False,
        is_primary=True,
    )

    with pytest.raises(ValidationError):
        contact.full_clean()


def make_address(customer, **overrides):
    values = {
        "customer": customer,
        "label": "Sede principal",
        "address_type": CustomerAddress.AddressType.DELIVERY,
        "address_line_1": "Av. Prueba 123",
        "district": "Lima",
        "province": "Lima",
        "department": "Lima",
    }
    values.update(overrides)
    return CustomerAddress(**values)


def test_only_one_active_primary_delivery_address_per_customer(customer):
    make_address(customer, is_primary_delivery=True).save()
    with pytest.raises(IntegrityError), transaction.atomic():
        make_address(customer, label="Otra", is_primary_delivery=True).save()


def test_billing_or_inactive_address_cannot_be_primary(customer):
    billing = make_address(
        customer,
        address_type=CustomerAddress.AddressType.BILLING,
        is_primary_delivery=True,
    )
    inactive = make_address(customer, is_active=False, is_primary_delivery=True)

    with pytest.raises(ValidationError):
        billing.full_clean()
    with pytest.raises(ValidationError):
        inactive.full_clean()


@pytest.mark.parametrize(
    "field,value",
    [("latitude", Decimal("90.000001")), ("longitude", Decimal("180.000001"))],
)
def test_address_coordinates_must_be_in_range(customer, field, value):
    address = make_address(customer, **{field: value})

    with pytest.raises(ValidationError):
        address.full_clean()


def test_address_defaults_to_peru_and_belongs_to_customer(customer):
    address = make_address(customer)
    address.full_clean()
    address.save()

    assert address.country == "Perú"
    assert address.customer == customer
