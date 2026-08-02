from io import StringIO

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.urls import reverse

from apps.users.constants import (
    AUDITOR_ROLE,
    CANONICAL_ROLES,
    SALES_ADVISOR_ROLE,
    SYSTEM_ADMIN_ROLE,
    WAREHOUSE_OPERATOR_ROLE,
)

pytestmark = pytest.mark.django_db


def test_sync_roles_is_idempotent_and_preserves_unknown_groups():
    unknown = Group.objects.create(name="Grupo legado")
    first_output = StringIO()
    second_output = StringIO()

    call_command("sync_roles", stdout=first_output)
    call_command("sync_roles", stdout=second_output)

    role_names = set(Group.objects.filter(name__in=CANONICAL_ROLES).values_list("name", flat=True))
    assert role_names == set(CANONICAL_ROLES)
    assert Group.objects.filter(pk=unknown.pk).exists()
    assert "Roles creados" in first_output.getvalue()
    assert "Roles conservados" in second_output.getvalue()
    assert (
        Group.objects.get(name=SYSTEM_ADMIN_ROLE)
        .permissions.filter(content_type__app_label="users", codename="manage_users")
        .exists()
    )
    auditor_codenames = set(
        Group.objects.get(name=AUDITOR_ROLE).permissions.values_list("codename", flat=True)
    )
    assert "view_security_audit" in auditor_codenames
    assert "view_master_data_audit" in auditor_codenames
    assert not {"manage_users", "assign_roles", "add_product", "change_product"}.intersection(
        auditor_codenames
    )
    for role in (SALES_ADVISOR_ROLE, WAREHOUSE_OPERATOR_ROLE):
        assert (
            not Group.objects.get(name=role)
            .permissions.filter(
                codename__in=("manage_users", "assign_roles", "view_security_audit")
            )
            .exists()
        )

    auditor = Group.objects.get(name=AUDITOR_ROLE)
    known_but_unexpected = Permission.objects.get(
        content_type__app_label="users", codename="manage_users"
    )
    unrelated = Permission.objects.get(
        content_type__app_label="audit", codename="view_securityauditevent"
    )
    auditor.permissions.add(known_but_unexpected, unrelated)
    call_command("sync_roles", verbosity=0)
    assert not auditor.permissions.filter(pk=known_but_unexpected.pk).exists()
    assert auditor.permissions.filter(pk=unrelated.pk).exists()


def _role_user(django_user_model, role_name, username):
    call_command("sync_roles", verbosity=0)
    user = django_user_model.objects.create_user(username=username, password="StrongPass!2468")
    user.groups.add(Group.objects.get(name=role_name))
    return user


def test_sensitive_views_redirect_anonymous_users(client):
    assert client.get(reverse("users:list")).status_code == 302
    assert client.get(reverse("audit:list")).status_code == 302


def test_anonymous_user_cannot_enumerate_management_targets(client, django_user_model):
    existing = django_user_model.objects.create_user(username="not-enumerable")

    existing_response = client.get(reverse("users:edit", args=(existing.pk,)))
    missing_response = client.get(reverse("users:edit", args=(999999,)))

    assert existing_response.status_code == 302
    assert missing_response.status_code == 302
    assert existing_response.url.startswith(reverse("users:login"))
    assert missing_response.url.startswith(reverse("users:login"))


def test_business_admin_can_manage_users_but_cannot_view_audit(client, django_user_model):
    admin_user = _role_user(django_user_model, SYSTEM_ADMIN_ROLE, "business-admin")
    client.force_login(admin_user)

    assert client.get(reverse("users:list")).status_code == 200
    assert client.get(reverse("audit:list")).status_code == 403


def test_auditor_can_view_audit_but_cannot_manage_users(client, django_user_model):
    auditor = _role_user(django_user_model, AUDITOR_ROLE, "auditor")
    client.force_login(auditor)

    assert client.get(reverse("audit:list")).status_code == 200
    assert client.get(reverse("users:list")).status_code == 403


@pytest.mark.parametrize("role", [SALES_ADVISOR_ROLE, WAREHOUSE_OPERATOR_ROLE])
def test_ordinary_roles_receive_403_for_user_management(client, django_user_model, role):
    ordinary = _role_user(django_user_model, role, f"user-{role[:4]}")
    client.force_login(ordinary)

    assert client.get(reverse("common:home")).status_code == 200
    assert client.get(reverse("users:list")).status_code == 403
