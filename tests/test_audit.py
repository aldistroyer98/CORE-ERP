import json

import pytest
from django.contrib import admin
from django.contrib.auth.models import Permission
from django.db import transaction
from django.urls import reverse

from apps.audit.admin import SecurityAuditEventAdmin
from apps.audit.models import SecurityAuditEvent
from apps.audit.services import (
    record_security_event,
    sanitize_fulfillment_metadata,
    sanitize_metadata,
)

pytestmark = pytest.mark.django_db


def test_metadata_sanitizer_removes_secrets_and_bounds_values():
    metadata = sanitize_metadata(
        {
            "password": "never",
            "api_token": "never",
            "Cookie": "never",
            "nested": {"password": "also-never", "safe": "kept"},
            "items": [{"api_token": "also-never", "action": "kept"}],
            "operation": "updated",
            "long": "x" * 1000,
        }
    )

    serialized = json.dumps(metadata).lower()
    assert all(word not in serialized for word in ("password", "token", "cookie", "never"))
    assert metadata["operation"] == "updated"
    assert len(metadata["long"]) == 300
    assert metadata["nested"] == {"safe": "kept"}
    assert metadata["items"] == [{"action": "kept"}]


def test_fulfillment_metadata_sanitizer_removes_nested_addresses_and_binary_values():
    metadata = sanitize_fulfillment_metadata(
        {
            "shipment_id": 7,
            "details": {
                "address_line_1": "No debe persistir",
                "postal_code": "00000",
                "status": "READY",
                "document": b"binary",
            },
            "items": [{"product": "P-1", "direccion": "Privada"}, bytearray(b"raw")],
        }
    )

    assert metadata == {
        "shipment_id": 7,
        "details": {"status": "READY"},
        "items": [{"product": "P-1"}],
    }


def test_audit_event_keeps_actor_and_target_separate(django_user_model, rf):
    actor = django_user_model.objects.create_user(username="actor")
    target = django_user_model.objects.create_user(username="target")
    request = rf.get("/", REMOTE_ADDR="127.0.0.1")

    event = record_security_event(
        SecurityAuditEvent.EventType.USER_UPDATED,
        request=request,
        actor=actor,
        target_user=target,
        metadata={"changed_fields": ["email"]},
    )

    assert event.actor == actor
    assert event.target_user == target
    assert event.ip_address == "127.0.0.1"
    assert "email" in event.metadata_display


def test_audit_admin_is_completely_read_only(rf):
    model_admin = SecurityAuditEventAdmin(SecurityAuditEvent, admin.site)
    request = rf.get("/admin/audit/securityauditevent/")

    assert model_admin.has_add_permission(request) is False
    assert model_admin.has_change_permission(request) is False
    assert model_admin.has_delete_permission(request) is False


def test_audit_has_no_mutation_routes():
    urlpatterns = __import__("apps.audit.urls", fromlist=["urlpatterns"]).urlpatterns
    route_names = {pattern.name for pattern in urlpatterns}

    assert route_names == {
        "list",
        "detail",
        "master-data-list",
        "inventory-list",
        "traceability-list",
        "commercial-request-list",
        "reservation-list",
        "fulfillment-list",
    }
    assert not {name for name in route_names if "create" in name or "delete" in name}


def test_database_audit_failure_does_not_poison_parent_transaction(django_user_model):
    with transaction.atomic():
        event = record_security_event("X" * 100)
        survivor = django_user_model.objects.create_user(username="transaction-survives")

    assert event is None
    assert survivor.pk is not None


def test_audit_list_filters_by_event_actor_and_target(client, django_user_model):
    auditor = django_user_model.objects.create_user(username="audit-reader")
    auditor.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="users",
            codename="view_security_audit",
        )
    )
    target = django_user_model.objects.create_user(username="filtered-target")
    SecurityAuditEvent.objects.create(
        event_type=SecurityAuditEvent.EventType.USER_UPDATED,
        actor=auditor,
        target_user=target,
    )
    SecurityAuditEvent.objects.create(event_type=SecurityAuditEvent.EventType.LOGIN_FAILED)
    client.force_login(auditor)

    response = client.get(
        reverse("audit:list"),
        {
            "event_type": SecurityAuditEvent.EventType.USER_UPDATED,
            "actor": "audit-reader",
            "target": "filtered-target",
        },
    )

    assert response.status_code == 200
    assert len(response.context["events"]) == 1
    assert response.context["events"][0].target_user == target
    assert (
        client.get(reverse("audit:detail", args=(response.context["events"][0].pk,))).status_code
        == 200
    )
