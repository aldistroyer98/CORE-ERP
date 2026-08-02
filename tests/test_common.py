from unittest.mock import patch

import pytest
from django.db.utils import OperationalError
from django.urls import reverse


def test_home_page_redirects_anonymous_user_to_application_login(client):
    response = client.get(reverse("common:home"))

    assert response.status_code == 302
    assert response.url == f"{reverse('users:login')}?next=/"


@pytest.mark.django_db
def test_home_page_returns_success_for_authenticated_user(client, django_user_model):
    user = django_user_model.objects.create_user(username="viewer", password="StrongPass!2468")
    client.force_login(user)

    response = client.get(reverse("common:home"))

    assert response.status_code == 200
    assert "CORE ERP" in response.content.decode()
    assert "Estas funciones aún no están implementadas" in response.content.decode()
    assert "home.html" in [template.name for template in response.templates]


@pytest.mark.django_db
def test_health_check_reports_healthy_database(client):
    response = client.get(reverse("common:health"))

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_health_check_reports_unavailable_database_without_sensitive_data(client):
    with patch(
        "apps.common.views.connection.cursor",
        side_effect=OperationalError("database-password-must-not-leak"),
    ):
        response = client.get(reverse("common:health"))

    payload = response.json()
    assert response.status_code == 503
    assert payload == {"status": "error", "database": "unavailable"}
    assert "password" not in response.content.decode().lower()
    assert set(payload) == {"status", "database"}
