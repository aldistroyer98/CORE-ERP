from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.audit.models import CommercialRequestAuditEvent
from apps.customers.models import CustomerAddress
from apps.orders.models import CommercialRequest
from apps.orders.services import (
    approve_commercial_request,
    cancel_commercial_request,
    observe_commercial_request,
    reject_commercial_request,
    resubmit_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
    update_commercial_request_draft,
)

pytestmark = pytest.mark.django_db


def _submit(request, users):
    return submit_commercial_request(
        request_id=request.pk,
        actor=users["advisor"],
        expected_version=request.version,
    ).request


def _review(request, users):
    request.refresh_from_db()
    return start_commercial_request_review(
        request_id=request.pk,
        actor=users["operator"],
        expected_version=request.version,
    ).request


def test_full_observe_resubmit_and_approve_workflow(order_request_factory, order_users):
    request = order_request_factory()
    _submit(request, order_users)
    _review(request, order_users)
    observed = observe_commercial_request(
        request_id=request.pk,
        actor=order_users["operator"],
        expected_version=3,
        note="Corregir condiciones de entrega",
    ).request
    assert observed.status == CommercialRequest.Status.OBSERVED
    assert observed.version == 4
    assert observed.status_history.count() == 4

    resubmitted = resubmit_commercial_request(
        request_id=request.pk,
        actor=order_users["advisor"],
        expected_version=4,
    ).request
    assert resubmitted.status == CommercialRequest.Status.SUBMITTED
    reviewed = _review(resubmitted, order_users)
    result = approve_commercial_request(
        request_id=request.pk,
        actor=order_users["operator"],
        expected_version=reviewed.version,
    )
    approved = result.request
    assert approved.status == CommercialRequest.Status.APPROVED
    assert approved.approved_at and approved.approved_by == order_users["operator"]
    assert result.warning
    assert approved.status_history.count() == 7


def test_rejection_requires_reason_and_is_terminal(order_request_factory, order_users):
    request = order_request_factory()
    _submit(request, order_users)
    _review(request, order_users)
    with pytest.raises(ValidationError, match="motivo"):
        reject_commercial_request(
            request_id=request.pk,
            actor=order_users["operator"],
            expected_version=3,
            note="",
        )
    rejected = reject_commercial_request(
        request_id=request.pk,
        actor=order_users["operator"],
        expected_version=3,
        note="Solicitud no viable",
    ).request
    assert rejected.status == CommercialRequest.Status.REJECTED
    assert rejected.rejected_at and rejected.rejected_by == order_users["operator"]
    with pytest.raises(ValidationError):
        submit_commercial_request(
            request_id=request.pk,
            actor=order_users["advisor"],
            expected_version=rejected.version,
        )


@pytest.mark.parametrize("state", ["DRAFT", "SUBMITTED", "UNDER_REVIEW", "OBSERVED", "APPROVED"])
def test_cancellation_from_each_allowed_state(state, order_request_factory, order_users):
    request = order_request_factory()
    actor = order_users["advisor"]
    if state != "DRAFT":
        _submit(request, order_users)
        request.refresh_from_db()
    if state in {"UNDER_REVIEW", "OBSERVED", "APPROVED"}:
        _review(request, order_users)
        request.refresh_from_db()
        actor = order_users["operator"]
    if state == "OBSERVED":
        observe_commercial_request(
            request_id=request.pk,
            actor=order_users["operator"],
            expected_version=request.version,
            note="Corregir",
        )
        request.refresh_from_db()
        actor = order_users["advisor"]
    elif state == "APPROVED":
        approve_commercial_request(
            request_id=request.pk,
            actor=order_users["operator"],
            expected_version=request.version,
        )
        request.refresh_from_db()
    result = cancel_commercial_request(
        request_id=request.pk,
        actor=actor,
        expected_version=request.version,
        note="Cancelación controlada de prueba",
    )
    assert result.request.status == CommercialRequest.Status.CANCELLED
    assert result.request.cancelled_at and result.request.cancelled_by == actor
    assert result.request.status_history.last().note == "Cancelación controlada de prueba"


def test_invalid_transitions_are_rejected_and_audited(order_request_factory, order_users):
    request = order_request_factory()
    with pytest.raises(ValidationError):
        approve_commercial_request(
            request_id=request.pk,
            actor=order_users["operator"],
            expected_version=1,
        )
    with pytest.raises(ValidationError):
        reject_commercial_request(
            request_id=request.pk,
            actor=order_users["operator"],
            expected_version=1,
            note="No corresponde",
        )
    _submit(request, order_users)
    request.refresh_from_db()
    with pytest.raises(ValidationError):
        approve_commercial_request(
            request_id=request.pk,
            actor=order_users["operator"],
            expected_version=request.version,
        )
    assert (
        CommercialRequestAuditEvent.objects.filter(
            commercial_request=request,
            event_type=CommercialRequestAuditEvent.EventType.TRANSITION_REJECTED,
        ).count()
        == 3
    )


def test_idempotent_transitions_do_not_duplicate_history_or_audit(
    order_request_factory, order_users
):
    request = order_request_factory()
    first = submit_commercial_request(
        request_id=request.pk, actor=order_users["advisor"], expected_version=1
    )
    second = submit_commercial_request(
        request_id=request.pk, actor=order_users["advisor"], expected_version=1
    )
    assert not first.already_applied
    assert second.already_applied
    assert request.status_history.count() == 2
    assert (
        CommercialRequestAuditEvent.objects.filter(
            commercial_request=request,
            event_type=CommercialRequestAuditEvent.EventType.REQUEST_SUBMITTED,
        ).count()
        == 1
    )


def test_stale_update_is_rejected_and_audited(order_request_factory, order_users):
    request = order_request_factory()
    with pytest.raises(ValidationError, match="versión actual"):
        update_commercial_request_draft(
            request_id=request.pk,
            actor=order_users["advisor"],
            expected_version=99,
            cleaned_data={"internal_notes": "Cambio obsoleto"},
            line_data=[
                {
                    "product": request.lines.get().product,
                    "requested_quantity": 2,
                    "notes": "",
                }
            ],
        )
    assert CommercialRequestAuditEvent.objects.filter(
        commercial_request=request,
        event_type=CommercialRequestAuditEvent.EventType.STALE_UPDATE_REJECTED,
    ).exists()


def test_frozen_request_cannot_be_edited(order_request_factory, order_users):
    request = order_request_factory()
    _submit(request, order_users)
    request.refresh_from_db()
    with pytest.raises(ValidationError, match="no admite edición"):
        update_commercial_request_draft(
            request_id=request.pk,
            actor=order_users["advisor"],
            expected_version=request.version,
            cleaned_data={"internal_notes": "No permitido"},
            line_data=[
                {
                    "product": request.lines.get().product,
                    "requested_quantity": 2,
                    "notes": "",
                }
            ],
        )


def test_snapshots_freeze_master_changes_and_refresh_on_resubmit(
    order_request_factory, order_users, order_customer
):
    request = order_request_factory()
    _submit(request, order_users)
    request.refresh_from_db()
    original_customer = request.customer_legal_name_snapshot
    original_address = request.address_line_1_snapshot
    original_contact = request.contact_name_snapshot
    customer, address, contact = order_customer
    customer.legal_name = "Cliente de Prueba Modificado"
    customer.save()
    address.address_line_1 = "Dirección de Prueba Modificada"
    address.save()
    contact.first_name = "Nombre Modificado"
    contact.save()
    request.refresh_from_db()
    assert request.customer_legal_name_snapshot == original_customer
    assert request.address_line_1_snapshot == original_address
    assert request.contact_name_snapshot == original_contact

    _review(request, order_users)
    request.refresh_from_db()
    observe_commercial_request(
        request_id=request.pk,
        actor=order_users["operator"],
        expected_version=request.version,
        note="Usar otra dirección",
    )
    alternate = CustomerAddress.objects.create(
        customer=customer,
        label="Sede alternativa",
        address_type=CustomerAddress.AddressType.DELIVERY,
        address_line_1="Dirección Alternativa 300",
        district="Distrito Alternativo",
        province="Provincia Alternativa",
        department="Departamento Alternativo",
    )
    request.refresh_from_db()
    update_commercial_request_draft(
        request_id=request.pk,
        actor=order_users["advisor"],
        expected_version=request.version,
        cleaned_data={
            "customer": customer,
            "delivery_address": alternate,
            "customer_contact": contact,
            "sales_advisor": order_users["advisor"],
            "priority": request.priority,
            "requested_delivery_date": timezone.localdate() + timedelta(days=10),
            "internal_notes": request.internal_notes,
            "delivery_instructions": request.delivery_instructions,
        },
        line_data=[
            {
                "product": request.lines.get().product,
                "requested_quantity": 7,
                "notes": "Actualizada",
            }
        ],
    )
    request.refresh_from_db()
    assert request.address_line_1_snapshot == original_address
    resubmit_commercial_request(
        request_id=request.pk,
        actor=order_users["advisor"],
        expected_version=request.version,
    )
    request.refresh_from_db()
    assert request.customer_legal_name_snapshot == "Cliente de Prueba Modificado"
    assert request.address_line_1_snapshot == "Dirección Alternativa 300"
    assert request.contact_name_snapshot.startswith("Nombre Modificado")


def test_inactive_product_blocks_approval_but_insufficient_stock_does_not(
    order_request_factory, order_users
):
    blocked = order_request_factory()
    _submit(blocked, order_users)
    _review(blocked, order_users)
    product = blocked.lines.get().product
    product.is_active = False
    product.save()
    with pytest.raises(ValidationError, match="activos"):
        approve_commercial_request(
            request_id=blocked.pk,
            actor=order_users["operator"],
            expected_version=3,
        )
    product.is_active = True
    product.save()
    result = approve_commercial_request(
        request_id=blocked.pk,
        actor=order_users["operator"],
        expected_version=3,
    )
    assert result.request.status == CommercialRequest.Status.APPROVED
    assert "insuficiente" in result.warning
