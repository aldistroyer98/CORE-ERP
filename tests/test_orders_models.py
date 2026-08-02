from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.models import CommercialRequestAuditEvent
from apps.customers.models import CustomerAddress, CustomerContact
from apps.orders.models import (
    CommercialRequest,
    CommercialRequestLine,
    CommercialRequestStatusHistory,
)

pytestmark = pytest.mark.django_db


def test_request_identity_defaults_and_required_customer(order_request_factory):
    request = order_request_factory()
    assert request.request_number == f"REQ-{request.pk:08d}"
    assert request.priority == CommercialRequest.Priority.NORMAL
    assert request.version == 1
    assert request.status == CommercialRequest.Status.DRAFT
    invalid = CommercialRequest(requested_delivery_date=timezone.localdate() + timedelta(days=1))
    with pytest.raises(ValidationError) as exc:
        invalid.full_clean()
    assert "customer" in exc.value.message_dict


def test_request_validates_customer_relationships_and_active_masters(
    order_users, order_customer, order_request_factory
):
    customer, address, contact = order_customer
    other = type(customer).objects.create(
        code="CUST-TEST-02",
        document_type=customer.DocumentType.OTHER,
        document_number="TEST-00002",
        legal_name="Cliente de Prueba Dos",
        customer_type=customer.CustomerType.PRIVATE,
    )
    other_address = CustomerAddress.objects.create(
        customer=other,
        label="Otra sede",
        address_type=CustomerAddress.AddressType.DELIVERY,
        address_line_1="Calle de Prueba 200",
        district="Distrito Dos",
        province="Provincia Dos",
        department="Departamento Dos",
    )
    other_contact = CustomerContact.objects.create(
        customer=other,
        first_name="Otro",
        last_name="Contacto",
        email="otro@example.invalid",
    )
    request = order_request_factory()
    request.delivery_address = other_address
    with pytest.raises(ValidationError, match="dirección no pertenece"):
        request.full_clean()
    request.delivery_address = address
    request.customer_contact = other_contact
    with pytest.raises(ValidationError, match="contacto no pertenece"):
        request.full_clean()
    request.customer_contact = contact
    address.is_primary_delivery = False
    address.is_active = False
    address.save()
    with pytest.raises(ValidationError, match="dirección debe estar activa"):
        request.full_clean()
    address.is_active = True
    address.save()
    contact.is_primary = False
    contact.is_active = False
    contact.save()
    with pytest.raises(ValidationError, match="contacto debe estar activo"):
        request.full_clean()


def test_request_validates_advisor_operator_and_required_date(order_users, order_request_factory):
    request = order_request_factory()
    request.sales_advisor.is_active = False
    request.sales_advisor.save()
    with pytest.raises(ValidationError, match="asesor debe estar activo"):
        request.full_clean()
    request.sales_advisor.is_active = True
    request.sales_advisor.save()
    request.assigned_operator = order_users["advisor"]
    with pytest.raises(ValidationError, match="rol autorizado"):
        request.full_clean()
    request.assigned_operator = order_users["operator"]
    request.requested_delivery_date = timezone.localdate() - timedelta(days=1)
    with pytest.raises(ValidationError, match="pasado"):
        request.full_clean()


def test_line_quantity_unit_and_uniqueness_constraints(
    order_request_factory, inventory_product, batch_product
):
    request = order_request_factory()
    line = request.lines.get()
    line.requested_quantity = Decimal("0")
    with pytest.raises(ValidationError, match="mayor que cero"):
        line.full_clean()
    line.requested_quantity = Decimal("1.5")
    with pytest.raises(ValidationError, match="no permite"):
        line.full_clean()

    with pytest.raises(IntegrityError), transaction.atomic():
        CommercialRequestLine.objects.create(
            request=request,
            line_number=2,
            product=inventory_product,
            requested_quantity=1,
        )
    line.product = inventory_product
    with pytest.raises(IntegrityError), transaction.atomic():
        CommercialRequestLine.objects.create(
            request=request,
            line_number=1,
            product=batch_product,
            requested_quantity=1,
        )


def test_maximum_one_hundred_lines_is_enforced_by_service(
    order_users, order_customer, inventory_product
):
    from apps.orders.services import create_commercial_request

    customer, address, contact = order_customer
    lines = [
        {"product": inventory_product, "requested_quantity": 1, "notes": ""} for _ in range(101)
    ]
    with pytest.raises(ValidationError, match="entre 1 y 100"):
        create_commercial_request(
            actor=order_users["advisor"],
            cleaned_data={
                "customer": customer,
                "delivery_address": address,
                "customer_contact": contact,
                "sales_advisor": order_users["advisor"],
                "requested_delivery_date": timezone.localdate() + timedelta(days=1),
            },
            line_data=lines,
        )


def test_snapshots_are_empty_in_draft_and_created_on_submit(order_request_factory, order_users):
    from apps.orders.services import submit_commercial_request

    request = order_request_factory()
    assert request.customer_legal_name_snapshot == ""
    assert request.lines.get().product_code_snapshot == ""
    submit_commercial_request(
        request_id=request.pk, actor=order_users["advisor"], expected_version=1
    )
    request.refresh_from_db()
    line = request.lines.get()
    assert request.customer_legal_name_snapshot == request.customer.legal_name
    assert request.address_line_1_snapshot == request.delivery_address.address_line_1
    assert request.contact_email_snapshot == request.customer_contact.email
    assert line.product_code_snapshot == line.product.code
    assert line.uom_code_snapshot == line.product.stock_uom.code


def test_history_audit_and_operational_records_are_immutable(order_request_factory, order_users):
    request = order_request_factory()
    history = request.status_history.get()
    event = CommercialRequestAuditEvent.objects.get(commercial_request=request)
    history.note = "Cambio"
    with pytest.raises(ValidationError, match="inmutable"):
        history.save()
    with pytest.raises(ValidationError, match="inmutable"):
        CommercialRequestStatusHistory.objects.filter(pk=history.pk).update(note="Cambio")
    event.metadata = {"changed": True}
    with pytest.raises(ValidationError, match="inmutables"):
        event.save()
    with pytest.raises(ValidationError, match="inmutables"):
        CommercialRequestAuditEvent.objects.filter(pk=event.pk).delete()
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        request.delete()
    with pytest.raises(ValidationError, match="no pueden eliminarse"):
        CommercialRequest.objects.filter(pk=request.pk).delete()


def test_terminal_request_and_frozen_lines_reject_direct_mutation(
    order_request_factory, order_users
):
    from apps.orders.services import (
        approve_commercial_request,
        start_commercial_request_review,
        submit_commercial_request,
    )

    request = order_request_factory()
    submit_commercial_request(
        request_id=request.pk, actor=order_users["advisor"], expected_version=1
    )
    start_commercial_request_review(
        request_id=request.pk, actor=order_users["operator"], expected_version=2
    )
    approve_commercial_request(
        request_id=request.pk, actor=order_users["operator"], expected_version=3
    )
    request.refresh_from_db()
    assert request.is_terminal
    request.internal_notes = "Mutación prohibida"
    with pytest.raises(ValidationError, match="terminales"):
        request.save()
    line = request.lines.get()
    line.notes = "Mutación prohibida"
    with pytest.raises(ValidationError, match="inmutables"):
        line.save()
    with pytest.raises(ValidationError, match="congeladas"):
        CommercialRequestLine.objects.filter(pk=line.pk).update(notes="Mutación masiva")
    with pytest.raises(ValidationError, match="mediante servicios"):
        CommercialRequest.objects.filter(pk=request.pk).update(internal_notes="Mutación masiva")
    with pytest.raises(ValidationError, match="congeladas"):
        line.delete()
