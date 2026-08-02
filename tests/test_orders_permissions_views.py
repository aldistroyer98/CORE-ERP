from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.orders.models import CommercialRequest
from apps.orders.policies import visible_commercial_requests
from apps.orders.services import (
    approve_commercial_request,
    assign_commercial_request,
    create_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
)

pytestmark = pytest.mark.django_db


def test_role_permission_matrix(order_users):
    advisor = order_users["advisor"]
    operator = order_users["operator"]
    warehouse_operator = order_users["warehouse_operator"]
    warehouse_manager = order_users["warehouse_manager"]
    auditor = order_users["auditor"]
    quality = order_users["quality"]
    admin = order_users["admin"]
    assert advisor.has_perm("orders.create_commercial_request")
    assert advisor.has_perm("orders.submit_commercial_request")
    assert not advisor.has_perm("orders.assign_commercial_request")
    assert not advisor.has_perm("orders.review_commercial_request")
    assert operator.has_perm("orders.view_all_commercial_requests")
    assert operator.has_perm("orders.approve_commercial_request")
    assert operator.has_perm("orders.reject_commercial_request")
    assert warehouse_operator.has_perm("orders.view_approved_commercial_requests")
    assert not warehouse_operator.has_perm("orders.view_commercial_request_availability")
    assert warehouse_manager.has_perm("orders.view_commercial_request_availability")
    assert not warehouse_manager.has_perm("orders.approve_commercial_request")
    assert auditor.has_perm("orders.view_commercial_request_audit")
    assert not auditor.has_perm("orders.cancel_commercial_request")
    assert not quality.has_perm("orders.view_commercialrequest")
    assert admin.has_perm("orders.view_all_commercial_requests")
    assert admin.has_perm("orders.approve_commercial_request")


def test_object_visibility_by_role(order_request_factory, order_users):
    own = order_request_factory()
    other = order_request_factory(
        actor=order_users["other_advisor"], advisor=order_users["other_advisor"]
    )
    assert list(visible_commercial_requests(order_users["advisor"])) == [own]
    assert set(visible_commercial_requests(order_users["operator"])) == {own, other}
    assert not visible_commercial_requests(order_users["warehouse_operator"]).exists()
    assert set(visible_commercial_requests(order_users["auditor"])) == {own, other}
    assert not visible_commercial_requests(order_users["quality"]).exists()

    submit_commercial_request(
        request_id=other.pk,
        actor=order_users["other_advisor"],
        expected_version=1,
    )
    start_commercial_request_review(
        request_id=other.pk,
        actor=order_users["operator"],
        expected_version=2,
    )
    approve_commercial_request(
        request_id=other.pk,
        actor=order_users["operator"],
        expected_version=3,
    )
    assert list(visible_commercial_requests(order_users["warehouse_operator"])) == [other]


def test_advisor_cannot_access_or_mutate_another_request(order_request_factory, order_users):
    other = order_request_factory(
        actor=order_users["other_advisor"], advisor=order_users["other_advisor"]
    )
    with pytest.raises(PermissionDenied):
        submit_commercial_request(
            request_id=other.pk,
            actor=order_users["advisor"],
            expected_version=1,
        )
    with pytest.raises(PermissionDenied):
        assign_commercial_request(
            request_id=other.pk,
            actor=order_users["advisor"],
            operator=order_users["operator"],
            expected_version=1,
        )


def test_operator_can_create_for_advisor_assign_and_reassign(
    order_users, order_customer, inventory_product
):
    customer, address, contact = order_customer
    request = create_commercial_request(
        actor=order_users["operator"],
        cleaned_data={
            "customer": customer,
            "delivery_address": address,
            "customer_contact": contact,
            "sales_advisor": order_users["advisor"],
            "requested_delivery_date": timezone.localdate() + timedelta(days=4),
        },
        line_data=[{"product": inventory_product, "requested_quantity": 1}],
    )
    assert request.sales_advisor == order_users["advisor"]
    submit_commercial_request(
        request_id=request.pk,
        actor=order_users["operator"],
        expected_version=1,
    )
    assigned = assign_commercial_request(
        request_id=request.pk,
        actor=order_users["operator"],
        operator=order_users["operator"],
        expected_version=2,
    )
    reassigned = assign_commercial_request(
        request_id=request.pk,
        actor=order_users["operator"],
        operator=order_users["other_operator"],
        expected_version=assigned.request.version,
    )
    assert reassigned.request.assigned_operator == order_users["other_operator"]


def test_anonymous_redirect_unauthorized_403_and_direct_object_404(
    client, order_request_factory, order_users
):
    request = order_request_factory(
        actor=order_users["other_advisor"], advisor=order_users["other_advisor"]
    )
    response = client.get(reverse("orders:list"))
    assert response.status_code == 302
    client.force_login(order_users["quality"])
    assert client.get(reverse("orders:list")).status_code == 403
    client.force_login(order_users["advisor"])
    assert client.get(reverse("orders:detail", args=[request.pk])).status_code == 404


def test_list_detail_and_buttons_follow_real_permissions(
    client, order_request_factory, order_users
):
    request = order_request_factory()
    client.force_login(order_users["advisor"])
    list_response = client.get(reverse("orders:list"))
    assert list_response.status_code == 200
    assert request.request_number in list_response.content.decode()
    detail = client.get(reverse("orders:detail", args=[request.pk]))
    content = detail.content.decode()
    assert detail.status_code == 200
    assert "Enviar" in content
    assert "Asignar operador" not in content
    assert "Aprobar" not in content

    client.force_login(order_users["operator"])
    detail = client.get(reverse("orders:detail", args=[request.pk]))
    assert "Enviar" in detail.content.decode()
    assert "Editar" not in detail.content.decode()


def test_sensitive_actions_require_post_and_csrf(order_request_factory, order_users):
    request = order_request_factory()
    client = Client(enforce_csrf_checks=True)
    client.force_login(order_users["advisor"])
    url = reverse("orders:submit", args=[request.pk])
    assert client.get(url).status_code == 405
    assert client.post(url, {"expected_version": 1}).status_code == 403


def test_post_submit_view_and_audit_page(order_request_factory, order_users, client):
    request = order_request_factory()
    client.force_login(order_users["advisor"])
    response = client.post(
        reverse("orders:submit", args=[request.pk]), {"expected_version": request.version}
    )
    assert response.status_code == 302
    request.refresh_from_db()
    assert request.status == CommercialRequest.Status.SUBMITTED
    client.force_login(order_users["auditor"])
    response = client.get(reverse("audit:commercial-request-list"))
    assert response.status_code == 200
    assert request.request_number in response.content.decode()


def test_create_edit_and_availability_pages(client, order_users, order_customer, inventory_product):
    customer, address, contact = order_customer
    client.force_login(order_users["advisor"])
    assert client.get(reverse("orders:create")).status_code == 200
    create_response = client.post(
        reverse("orders:create"),
        {
            "customer": customer.pk,
            "delivery_address": address.pk,
            "customer_contact": contact.pk,
            "sales_advisor": order_users["advisor"].pk,
            "priority": CommercialRequest.Priority.HIGH,
            "requested_delivery_date": (timezone.localdate() + timedelta(days=7)).isoformat(),
            "internal_notes": "Creada desde interfaz",
            "delivery_instructions": "Entrega de interfaz",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": inventory_product.pk,
            "lines-0-requested_quantity": "2",
            "lines-0-notes": "Línea web",
        },
    )
    assert create_response.status_code == 302
    request = CommercialRequest.objects.get(internal_notes="Creada desde interfaz")
    edit_response = client.post(
        reverse("orders:edit", args=[request.pk]),
        {
            "expected_version": request.version,
            "customer": customer.pk,
            "delivery_address": address.pk,
            "customer_contact": contact.pk,
            "sales_advisor": order_users["advisor"].pk,
            "priority": CommercialRequest.Priority.URGENT,
            "requested_delivery_date": (timezone.localdate() + timedelta(days=8)).isoformat(),
            "internal_notes": "Editada desde interfaz",
            "delivery_instructions": "Entrega editada",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-id": request.lines.get().pk,
            "lines-0-request": request.pk,
            "lines-0-product": inventory_product.pk,
            "lines-0-requested_quantity": "3",
            "lines-0-notes": "Línea editada",
        },
    )
    assert edit_response.status_code == 302
    request.refresh_from_db()
    assert request.priority == CommercialRequest.Priority.URGENT
    assert request.version == 2
    availability = client.get(reverse("orders:availability", args=[request.pk]))
    assert availability.status_code == 200
    assert "no reserva" in availability.content.decode().lower()


def test_list_modes_search_and_filters(client, order_request_factory, order_users):
    request = order_request_factory()
    client.force_login(order_users["operator"])
    assert client.get(reverse("orders:review")).status_code == 200
    client.force_login(order_users["advisor"])
    mine = client.get(reverse("orders:mine"), {"q": request.request_number})
    assert request.request_number in mine.content.decode()
    filtered = client.get(
        reverse("orders:list"),
        {
            "q": request.customer.legal_name,
            "status": CommercialRequest.Status.DRAFT,
            "priority": CommercialRequest.Priority.NORMAL,
        },
    )
    assert request.request_number in filtered.content.decode()


def test_invalid_forms_and_frozen_edit_are_rejected(client, order_request_factory, order_users):
    request = order_request_factory()
    client.force_login(order_users["advisor"])
    assert client.post(reverse("orders:submit", args=[request.pk]), {}).status_code == 302
    assert client.post(reverse("orders:create"), {}).status_code == 400
    submit_commercial_request(
        request_id=request.pk, actor=order_users["advisor"], expected_version=1
    )
    assert client.get(reverse("orders:edit", args=[request.pk])).status_code == 403
    wrong_transition = client.post(
        reverse("orders:submit", args=[request.pk]), {"expected_version": request.version}
    )
    assert wrong_transition.status_code == 302


def test_transition_views_cover_assignment_review_observation_and_approval(
    client, order_request_factory, order_users
):
    request = order_request_factory()
    submit_commercial_request(
        request_id=request.pk, actor=order_users["advisor"], expected_version=1
    )
    client.force_login(order_users["operator"])
    response = client.post(
        reverse("orders:assign", args=[request.pk]),
        {"expected_version": 2, "operator": order_users["operator"].pk},
    )
    assert response.status_code == 302
    request.refresh_from_db()
    client.post(
        reverse("orders:start-review", args=[request.pk]),
        {"expected_version": request.version},
    )
    request.refresh_from_db()
    observed = client.post(
        reverse("orders:observe", args=[request.pk]),
        {"expected_version": request.version, "note": "Observación web"},
    )
    assert observed.status_code == 302
    request.refresh_from_db()
    client.force_login(order_users["advisor"])
    client.post(
        reverse("orders:resubmit", args=[request.pk]),
        {"expected_version": request.version},
    )
    request.refresh_from_db()
    client.force_login(order_users["operator"])
    client.post(
        reverse("orders:start-review", args=[request.pk]),
        {"expected_version": request.version},
    )
    request.refresh_from_db()
    approved = client.post(
        reverse("orders:approve", args=[request.pk]),
        {"expected_version": request.version},
        follow=True,
    )
    assert "disponibilidad informativa insuficiente" in approved.content.decode()


def test_commercial_audit_all_filters_and_invalid_filter(
    client, order_request_factory, order_users
):
    request = order_request_factory()
    submit_commercial_request(
        request_id=request.pk, actor=order_users["advisor"], expected_version=1
    )
    request.refresh_from_db()
    client.force_login(order_users["auditor"])
    today = timezone.localdate().isoformat()
    response = client.get(
        reverse("audit:commercial-request-list"),
        {
            "event_type": "REQUEST_SUBMITTED",
            "actor": order_users["advisor"].username,
            "request_number": request.request_number,
            "customer": request.customer_legal_name_snapshot,
            "status": CommercialRequest.Status.SUBMITTED,
            "date_from": today,
            "date_to": today,
        },
    )
    assert response.status_code == 200
    assert request.request_number in response.content.decode()
    assert (
        client.get(
            reverse("audit:commercial-request-list"), {"date_from": "not-a-date"}
        ).status_code
        == 200
    )
    assert (
        client.get(
            reverse("audit:commercial-request-list"), {"request_number": "invalid"}
        ).status_code
        == 200
    )


def test_view_error_paths_enforce_object_authorization(
    client, order_request_factory, order_users, order_customer, inventory_product
):
    other = order_request_factory(
        actor=order_users["other_advisor"], advisor=order_users["other_advisor"]
    )
    client.force_login(order_users["advisor"])
    assert client.get(reverse("orders:edit", args=[other.pk])).status_code == 403
    assert (
        client.post(reverse("orders:submit", args=[other.pk]), {"expected_version": 1}).status_code
        == 403
    )

    client.force_login(order_users["operator"])
    assert client.get(reverse("orders:edit", args=[other.pk])).status_code == 403
    draft = order_request_factory()
    invalid_transition = client.post(
        reverse("orders:approve", args=[draft.pk]), {"expected_version": 1}
    )
    assert invalid_transition.status_code == 302

    client.force_login(order_users["advisor"])
    customer, address, contact = order_customer
    stale_edit = client.post(
        reverse("orders:edit", args=[draft.pk]),
        {
            "expected_version": 99,
            "customer": customer.pk,
            "delivery_address": address.pk,
            "customer_contact": contact.pk,
            "sales_advisor": order_users["advisor"].pk,
            "priority": CommercialRequest.Priority.NORMAL,
            "requested_delivery_date": (timezone.localdate() + timedelta(days=3)).isoformat(),
            "internal_notes": "Stale",
            "delivery_instructions": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-id": draft.lines.get().pk,
            "lines-0-request": draft.pk,
            "lines-0-product": inventory_product.pk,
            "lines-0-requested_quantity": "1",
            "lines-0-notes": "",
        },
    )
    assert stale_edit.status_code == 400
