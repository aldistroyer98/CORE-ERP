import os

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.core.exceptions import ImproperlyConfigured
from django.urls import resolve, reverse

from config.settings.validators import validate_production_settings


def test_custom_user_model_is_configured():
    user_model = get_user_model()

    assert settings.AUTH_USER_MODEL == "users.User"
    assert user_model.__module__ == "apps.users.models"


def test_database_configuration_uses_only_postgresql():
    database = settings.DATABASES["default"]

    assert database["ENGINE"] == "django.db.backends.postgresql"
    assert "sqlite" not in database["ENGINE"].lower()


def test_admin_url_is_available():
    match = resolve(reverse("admin:index"))

    assert match.url_name == "index"
    assert match.app_name == "admin"


def test_admin_login_page_returns_success(client):
    response = client.get(reverse("admin:login"))

    assert response.status_code == 200
    assert "admin/login.html" in [template.name for template in response.templates]


def test_templates_and_static_files_are_configured():
    assert settings.TEMPLATES[0]["DIRS"]
    assert settings.TEMPLATES[0]["APP_DIRS"] is True
    assert settings.STATIC_URL == "/static/"
    assert settings.STATICFILES_DIRS
    assert finders.find("css/app.css") is not None


def test_test_settings_are_active():
    assert os.environ["DJANGO_SETTINGS_MODULE"] == "config.settings.test"
    assert settings.DEBUG is False
    assert settings.LANGUAGE_CODE == "es"
    assert settings.TIME_ZONE == "America/Lima"


@pytest.mark.parametrize(
    ("overrides", "expected_message"),
    [
        ({"debug": True}, "DJANGO_DEBUG"),
        ({"secret_key": "short"}, "DJANGO_SECRET_KEY"),
        ({"allowed_hosts": []}, "DJANGO_ALLOWED_HOSTS"),
        ({"csrf_trusted_origins": []}, "DJANGO_CSRF_TRUSTED_ORIGINS"),
    ],
)
def test_production_rejects_unsafe_configuration(overrides, expected_message):
    values = {
        "debug": False,
        "secret_key": "a-production-only-secret-key-with-more-than-fifty-characters",
        "unsafe_secret_key": "unsafe-development-key",
        "allowed_hosts": ["erp.example.invalid"],
        "csrf_trusted_origins": ["https://erp.example.invalid"],
    }
    values.update(overrides)

    with pytest.raises(ImproperlyConfigured, match=expected_message):
        validate_production_settings(**values)
