import json
from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse

from apps.audit.models import SecurityAuditEvent

pytestmark = pytest.mark.django_db


@pytest.fixture
def user(django_user_model):
    return django_user_model.objects.create_user(
        username="ana",
        password="StrongPass!2468",
        first_name="Ana",
        email="ANA@EXAMPLE.COM",
    )


def test_login_uses_spanish_generic_errors_and_audits_failures(client):
    response = client.post(
        reverse("users:login"),
        {"username": "ana", "password": "NeverPersistThisSecret!"},
        HTTP_USER_AGENT="pytest-browser",
    )

    assert response.status_code == 200
    assert "Usuario o contraseña incorrectos" in response.content.decode()
    event = SecurityAuditEvent.objects.get(event_type=SecurityAuditEvent.EventType.LOGIN_FAILED)
    serialized = json.dumps(event.metadata).lower()
    assert "neverpersistthissecret" not in serialized
    assert all(word not in serialized for word in ("password", "token", "cookie", "secret"))
    assert event.actor is None
    assert event.user_agent == "pytest-browser"


def test_inactive_and_unknown_users_receive_same_login_error(client, django_user_model):
    django_user_model.objects.create_user(
        username="inactive",
        password="StrongPass!2468",
        is_active=False,
    )

    inactive_response = client.post(
        reverse("users:login"),
        {"username": "inactive", "password": "StrongPass!2468"},
    )
    unknown_response = client.post(
        reverse("users:login"),
        {"username": "unknown", "password": "StrongPass!2468"},
    )

    generic_error = "Usuario o contraseña incorrectos"
    assert generic_error in inactive_response.content.decode()
    assert generic_error in unknown_response.content.decode()


def test_successful_login_uses_safe_next_and_creates_event(client, user):
    response = client.post(
        f"{reverse('users:login')}?next=https://evil.example/steal",
        {
            "username": user.username,
            "password": "StrongPass!2468",
            "next": "https://evil.example/steal",
        },
    )

    assert response.status_code == 302
    assert response.url == reverse("common:home")
    event = SecurityAuditEvent.objects.get(event_type=SecurityAuditEvent.EventType.LOGIN_SUCCEEDED)
    assert event.actor == user
    assert event.target_user == user


def test_logout_accepts_only_post_and_creates_event(client, user):
    client.force_login(user)

    assert client.get(reverse("users:logout")).status_code == 405
    response = client.post(reverse("users:logout"))

    assert response.status_code == 302
    assert response.url == reverse("users:login")
    assert SecurityAuditEvent.objects.filter(
        event_type=SecurityAuditEvent.EventType.LOGOUT,
        actor=user,
    ).exists()


def test_temporary_password_forces_change_then_keeps_session(client, user):
    user.must_change_password = True
    user.save()
    client.force_login(user)

    response = client.get(reverse("common:home"))
    assert response.status_code == 302
    assert response.url == reverse("users:password_change")

    response = client.post(
        reverse("users:password_change"),
        {
            "old_password": "StrongPass!2468",
            "new_password1": "DifferentStrongPass!8642",
            "new_password2": "DifferentStrongPass!8642",
        },
    )

    assert response.status_code == 302
    user.refresh_from_db()
    assert user.must_change_password is False
    assert user.check_password("DifferentStrongPass!8642")
    assert client.get(reverse("common:home")).status_code == 200
    assert SecurityAuditEvent.objects.filter(
        event_type=SecurityAuditEvent.EventType.PASSWORD_CHANGED,
        actor=user,
    ).exists()


def test_profile_requires_login_and_normalizes_email(client, user):
    assert client.get(reverse("users:profile")).status_code == 302
    client.force_login(user)
    assert client.get(reverse("users:profile")).status_code == 200
    assert client.get(reverse("users:password_change")).status_code == 200

    response = client.post(
        reverse("users:profile"),
        {
            "first_name": "Ana María",
            "last_name": "Ramos",
            "email": "ANA.NEW@EXAMPLE.COM",
            "phone": "999111222",
        },
    )

    assert response.status_code == 302
    user.refresh_from_db()
    assert user.email == "ana.new@example.com"
    assert user.phone == "999111222"
    assert SecurityAuditEvent.objects.filter(
        event_type=SecurityAuditEvent.EventType.USER_UPDATED,
        target_user=user,
    ).exists()


def test_audit_failure_does_not_break_login(client, user):
    with patch("apps.audit.services.SecurityAuditEvent.objects.create", side_effect=RuntimeError):
        response = client.post(
            reverse("users:login"),
            {"username": user.username, "password": "StrongPass!2468"},
        )

    assert response.status_code == 302


def test_login_rejects_post_without_csrf_token():
    csrf_client = Client(enforce_csrf_checks=True)

    response = csrf_client.post(
        reverse("users:login"),
        {"username": "anyone", "password": "not-relevant"},
    )

    assert response.status_code == 403
