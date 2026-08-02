from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import AnonymousUser, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.utils import timezone

from apps.audit.admin import CommercialRequestAuditEventAdmin
from apps.audit.models import CommercialRequestAuditEvent
from apps.customers.models import CustomerAddress
from apps.inventory.models import StockBalance
from apps.orders.admin import (
    CommercialRequestAdmin,
    CommercialRequestLineInline,
    CommercialRequestStatusHistoryAdmin,
)
from apps.orders.models import (
    CommercialRequest,
    CommercialRequestLine,
    CommercialRequestStatusHistory,
)
from apps.orders.policies import require_active_permission, visible_commercial_requests
from apps.orders.services import (
    _record_rejection,
    approve_commercial_request,
    assign_commercial_request,
    cancel_commercial_request,
    create_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
    update_commercial_request_draft,
)

pytestmark = pytest.mark.django_db


def test_model_edge_validations(order_request_factory, order_users, order_customer):
    request = order_request_factory()
    customer, address, contact = order_customer
    customer.is_active = False
    customer.save()
    with pytest.raises(ValidationError, match="cliente debe estar activo"):
        request.full_clean()
    customer.is_active = True
    customer.save()
    address.address_type = CustomerAddress.AddressType.BILLING
    address.is_primary_delivery = False
    address.save()
    with pytest.raises(ValidationError, match="admitir entregas"):
        request.full_clean()
    address.address_type = CustomerAddress.AddressType.DELIVERY
    address.save()
    order_users["operator"].is_active = False
    order_users["operator"].save()
    request.assigned_operator = order_users["operator"]
    with pytest.raises(ValidationError, match="activo"):
        request.full_clean()
    assert str(CommercialRequest()) == "REQ-NUEVA · Sin cliente"
    assert str(request.lines.get()).startswith(request.request_number)


def test_direct_state_version_snapshot_and_business_changes_are_blocked(
    order_request_factory,
):
    request = order_request_factory()
    request.status = CommercialRequest.Status.SUBMITTED
    with pytest.raises(ValidationError, match="workflow"):
        request.save()
    request.refresh_from_db()
    request.version += 1
    with pytest.raises(ValidationError, match="versión"):
        request.save()
    request.refresh_from_db()
    request.customer_code_snapshot = "MUTATED"
    with pytest.raises(ValidationError, match="snapshots"):
        request.save()
    request.refresh_from_db()
    request.internal_notes = "Mutated"
    with pytest.raises(ValidationError, match="servicios"):
        request.save()
    assert CommercialRequest.objects.filter(pk=request.pk).update(updated_by=None) == 1


def test_line_queryset_and_history_edge_guards(order_request_factory):
    request = order_request_factory()
    line = request.lines.get()
    assert (
        CommercialRequestLine.objects.filter(pk=line.pk).update(notes="Permitido en borrador") == 1
    )
    with pytest.raises(ValidationError, match="snapshots"):
        CommercialRequestLine.objects.filter(pk=line.pk).update(product_code_snapshot="X")
    history = request.status_history.get()
    with pytest.raises(ValidationError, match="inmutable"):
        history.delete()
    with pytest.raises(ValidationError, match="inmutable"):
        CommercialRequestStatusHistory.objects.filter(pk=history.pk).delete()
    assert "DRAFT" in str(history)
    invalid = CommercialRequestStatusHistory(
        request=request,
        from_status=CommercialRequest.Status.UNDER_REVIEW,
        to_status=CommercialRequest.Status.REJECTED,
        request_version=2,
    )
    with pytest.raises(ValidationError, match="motivo"):
        invalid.full_clean()


def test_line_instance_and_frozen_queryset_edges(order_request_factory, order_users):
    draft = order_request_factory()
    line = draft.lines.get()
    line.product_code_snapshot = "MANUAL"
    with pytest.raises(ValidationError, match="protegidos"):
        line.save()
    line.refresh_from_db()
    line.product.is_active = False
    line.product.save()
    with pytest.raises(ValidationError, match="producto debe estar activo"):
        line.full_clean()
    line.product.is_active = True
    line.product.save()
    product = line.product
    line.delete()
    CommercialRequestLine.objects.create(
        request=draft,
        line_number=1,
        product=product,
        requested_quantity=1,
    )
    submit_commercial_request(request_id=draft.pk, actor=order_users["advisor"], expected_version=1)
    frozen = CommercialRequestLine.objects.select_related("request").get(request=draft)
    with pytest.raises(ValidationError, match="solicitud no admite"):
        frozen.full_clean()
    with pytest.raises(ValidationError, match="congeladas"):
        CommercialRequestLine.objects.filter(pk=frozen.pk).delete()


def test_duplicate_payload_empty_submission_and_inactive_dependencies(
    order_users, order_customer, inventory_product
):
    customer, address, contact = order_customer
    data = {
        "customer": customer,
        "delivery_address": address,
        "customer_contact": contact,
        "sales_advisor": order_users["advisor"],
        "requested_delivery_date": timezone.localdate() + timedelta(days=2),
    }
    with pytest.raises(ValidationError, match="repetir"):
        create_commercial_request(
            actor=order_users["operator"],
            cleaned_data=data,
            line_data=[
                {"product": inventory_product, "requested_quantity": 1},
                {"product": inventory_product, "requested_quantity": 2},
            ],
        )
    request = create_commercial_request(
        actor=order_users["advisor"],
        cleaned_data={**data, "status": CommercialRequest.Status.APPROVED, "version": 99},
        line_data=[{"product": inventory_product, "requested_quantity": 1}],
    )
    assert request.status == CommercialRequest.Status.DRAFT
    assert request.version == 1
    request.lines.all().delete()
    with pytest.raises(ValidationError, match="entre 1 y 100"):
        submit_commercial_request(
            request_id=request.pk, actor=order_users["advisor"], expected_version=1
        )

    another = create_commercial_request(
        actor=order_users["advisor"],
        cleaned_data=data,
        line_data=[{"product": inventory_product, "requested_quantity": 1}],
    )
    inventory_product.category.is_active = False
    inventory_product.category.save()
    with pytest.raises(ValidationError, match="categoría"):
        submit_commercial_request(
            request_id=another.pk, actor=order_users["advisor"], expected_version=1
        )


def test_assignment_edge_cases(order_request_factory, order_users):
    request = order_request_factory()
    with pytest.raises(ValidationError, match="no admite asignación"):
        assign_commercial_request(
            request_id=request.pk,
            actor=order_users["operator"],
            operator=order_users["operator"],
            expected_version=1,
        )
    submit_commercial_request(
        request_id=request.pk, actor=order_users["advisor"], expected_version=1
    )
    with pytest.raises(ValidationError, match="activo y autorizado"):
        assign_commercial_request(
            request_id=request.pk,
            actor=order_users["operator"],
            operator=order_users["advisor"],
            expected_version=2,
        )
    assigned = assign_commercial_request(
        request_id=request.pk,
        actor=order_users["operator"],
        operator=order_users["operator"],
        expected_version=2,
    )
    repeated = assign_commercial_request(
        request_id=request.pk,
        actor=order_users["operator"],
        operator=order_users["operator"],
        expected_version=2,
    )
    assert assigned.request.version == 3
    assert repeated.already_applied
    with pytest.raises(PermissionDenied, match="operador asignado"):
        start_commercial_request_review(
            request_id=request.pk,
            actor=order_users["other_operator"],
            expected_version=3,
        )


def test_approval_with_sufficient_stock_has_no_warning(
    order_request_factory, order_users, inventory_product, inventory_warehouse
):
    request = order_request_factory(quantity=2)
    StockBalance.objects.create(
        product=inventory_product,
        warehouse=inventory_warehouse,
        physical_quantity=Decimal("5"),
    )
    submit_commercial_request(
        request_id=request.pk, actor=order_users["advisor"], expected_version=1
    )
    start_commercial_request_review(
        request_id=request.pk, actor=order_users["operator"], expected_version=2
    )
    result = approve_commercial_request(
        request_id=request.pk, actor=order_users["operator"], expected_version=3
    )
    assert result.warning == ""


def test_inactive_customer_and_unauthorized_cancellation_are_rejected(
    order_request_factory, order_users
):
    request = order_request_factory()
    submit_commercial_request(
        request_id=request.pk, actor=order_users["advisor"], expected_version=1
    )
    start_commercial_request_review(
        request_id=request.pk, actor=order_users["operator"], expected_version=2
    )
    request.customer.is_active = False
    request.customer.save()
    with pytest.raises(ValidationError, match="cliente inactivo"):
        approve_commercial_request(
            request_id=request.pk, actor=order_users["operator"], expected_version=3
        )
    with pytest.raises(PermissionDenied, match="operador asignado"):
        cancel_commercial_request(
            request_id=request.pk,
            actor=order_users["other_operator"],
            expected_version=3,
            note="No autorizado",
        )


def test_policy_rejects_inactive_anonymous_and_missing_permission(order_users):
    assert not visible_commercial_requests(AnonymousUser()).exists()
    inactive = order_users["quality"]
    inactive.is_active = False
    inactive.save()
    with pytest.raises(PermissionDenied, match="activo"):
        require_active_permission(inactive, "orders.create_commercial_request")
    with pytest.raises(PermissionDenied, match="permiso"):
        require_active_permission(
            order_users["warehouse_operator"], "orders.create_commercial_request"
        )


def test_update_admin_branch_and_unknown_fields(order_request_factory, order_users):
    request = order_request_factory()
    line = request.lines.get()
    updated = update_commercial_request_draft(
        request_id=request.pk,
        actor=order_users["admin"],
        expected_version=1,
        cleaned_data={"internal_notes": "Administrada", "unknown_field": "ignored"},
        line_data=[{"product": line.product, "requested_quantity": 2}],
    )
    assert updated.internal_notes == "Administrada"


def test_service_authorization_and_admin_edges(order_request_factory, order_users):
    other = order_request_factory(
        actor=order_users["other_advisor"], advisor=order_users["other_advisor"]
    )
    line = other.lines.get()
    with pytest.raises(PermissionDenied, match="propietario"):
        update_commercial_request_draft(
            request_id=other.pk,
            actor=order_users["operator"],
            expected_version=1,
            cleaned_data={"internal_notes": "No autorizado"},
            line_data=[{"product": line.product, "requested_quantity": 1}],
        )

    admin_cancel = order_request_factory()
    cancelled = cancel_commercial_request(
        request_id=admin_cancel.pk,
        actor=order_users["admin"],
        expected_version=1,
        note="Cancelación administrativa",
    )
    assert cancelled.request.status == CommercialRequest.Status.CANCELLED

    admin_approval = order_request_factory()
    submit_commercial_request(
        request_id=admin_approval.pk, actor=order_users["advisor"], expected_version=1
    )
    start_commercial_request_review(
        request_id=admin_approval.pk, actor=order_users["operator"], expected_version=2
    )
    approved = approve_commercial_request(
        request_id=admin_approval.pk, actor=order_users["admin"], expected_version=3
    )
    assert approved.request.status == CommercialRequest.Status.APPROVED
    with pytest.raises(PermissionDenied, match="estado actual"):
        cancel_commercial_request(
            request_id=admin_approval.pk,
            actor=order_users["advisor"],
            expected_version=4,
            note="No autorizada",
        )


def test_review_role_and_empty_approval_edges(order_request_factory, order_users):
    request = order_request_factory()
    submit_commercial_request(
        request_id=request.pk, actor=order_users["advisor"], expected_version=1
    )
    review_permission = Permission.objects.get(
        content_type__app_label="orders", codename="review_commercial_request"
    )
    order_users["advisor"].user_permissions.add(review_permission)
    for attribute in ("_perm_cache", "_user_perm_cache"):
        if hasattr(order_users["advisor"], attribute):
            delattr(order_users["advisor"], attribute)
    with pytest.raises(PermissionDenied, match="operador comercial"):
        start_commercial_request_review(
            request_id=request.pk, actor=order_users["advisor"], expected_version=2
        )

    reviewed = order_request_factory()
    submit_commercial_request(
        request_id=reviewed.pk, actor=order_users["advisor"], expected_version=1
    )
    start_commercial_request_review(
        request_id=reviewed.pk, actor=order_users["operator"], expected_version=2
    )
    line_table = CommercialRequestLine._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(f'DELETE FROM "{line_table}" WHERE request_id = %s', [reviewed.pk])
    with pytest.raises(ValidationError, match="entre 1 y 100"):
        approve_commercial_request(
            request_id=reviewed.pk, actor=order_users["operator"], expected_version=3
        )


def test_rejection_without_existing_request_is_a_noop(order_users):
    before = CommercialRequestAuditEvent.objects.count()
    _record_rejection(
        request_id=999999,
        actor=order_users["operator"],
        event_type=CommercialRequestAuditEvent.EventType.TRANSITION_REJECTED,
        action="missing",
        error=ValidationError("missing"),
    )
    assert CommercialRequestAuditEvent.objects.count() == before


def test_order_and_audit_admin_are_strictly_read_only():
    site = AdminSite()
    request_admin = CommercialRequestAdmin(CommercialRequest, site)
    history_admin = CommercialRequestStatusHistoryAdmin(CommercialRequestStatusHistory, site)
    audit_admin = CommercialRequestAuditEventAdmin(CommercialRequestAuditEvent, site)
    inline = CommercialRequestLineInline(CommercialRequest, site)
    assert not inline.has_add_permission(None)
    for model_admin in (request_admin, history_admin, audit_admin):
        assert not model_admin.has_add_permission(None)
        assert not model_admin.has_change_permission(None)
        assert not model_admin.has_delete_permission(None)
