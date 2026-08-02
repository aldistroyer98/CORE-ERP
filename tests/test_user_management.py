import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.urls import reverse

from apps.audit.models import SecurityAuditEvent
from apps.users.constants import SALES_ADVISOR_ROLE, SYSTEM_ADMIN_ROLE

pytestmark = pytest.mark.django_db


@pytest.fixture
def business_admin(django_user_model):
    call_command("sync_roles", verbosity=0)
    user = django_user_model.objects.create_user(username="manager", password="StrongPass!2468")
    user.groups.add(Group.objects.get(name=SYSTEM_ADMIN_ROLE))
    return user


def test_admin_creates_user_with_hashed_temporary_password(
    client, business_admin, django_user_model
):
    client.force_login(business_admin)
    response = client.post(
        reverse("users:create"),
        {
            "username": "new-user",
            "first_name": "Nuevo",
            "last_name": "Usuario",
            "email": "NEW@EXAMPLE.COM",
            "employee_code": " EMP-001 ",
            "phone": "999222333",
            "job_title": "Operador",
            "password1": "TemporaryStrong!2468",
            "password2": "TemporaryStrong!2468",
            "is_staff": "on",
            "is_superuser": "on",
        },
    )

    assert response.status_code == 302
    created = django_user_model.objects.get(username="new-user")
    assert created.check_password("TemporaryStrong!2468")
    assert created.password != "TemporaryStrong!2468"
    assert created.must_change_password is True
    assert created.employee_code == "EMP-001"
    assert created.email == "new@example.com"
    assert created.is_staff is False
    assert created.is_superuser is False
    assert SecurityAuditEvent.objects.filter(
        event_type=SecurityAuditEvent.EventType.USER_CREATED,
        actor=business_admin,
        target_user=created,
    ).exists()


def test_admin_updates_only_safe_fields(client, business_admin, django_user_model):
    target = django_user_model.objects.create_user(username="target", password="StrongPass!2468")
    client.force_login(business_admin)

    response = client.post(
        reverse("users:edit", args=(target.pk,)),
        {
            "username": "target-updated",
            "first_name": "Target",
            "last_name": "Updated",
            "email": "TARGET@EXAMPLE.COM",
            "employee_code": "",
            "phone": "",
            "job_title": "Asistente",
            "is_staff": "on",
            "is_superuser": "on",
            "password": "raw-secret",
        },
    )

    assert response.status_code == 302
    target.refresh_from_db()
    assert target.username == "target-updated"
    assert target.email == "target@example.com"
    assert target.is_staff is False
    assert target.is_superuser is False
    assert target.check_password("StrongPass!2468")


def test_role_assignment_accepts_only_canonical_groups(client, business_admin, django_user_model):
    target = django_user_model.objects.create_user(username="target", password="StrongPass!2468")
    canonical = Group.objects.get(name=SALES_ADVISOR_ROLE)
    unknown = Group.objects.create(name="Grupo no canónico")
    client.force_login(business_admin)

    invalid = client.post(reverse("users:roles", args=(target.pk,)), {"roles": [unknown.pk]})
    assert invalid.status_code == 200
    assert not target.groups.filter(pk=unknown.pk).exists()

    valid = client.post(reverse("users:roles", args=(target.pk,)), {"roles": [canonical.pk]})
    assert valid.status_code == 302
    assert target.groups.filter(pk=canonical.pk).exists()
    assert SecurityAuditEvent.objects.filter(
        event_type=SecurityAuditEvent.EventType.ROLES_CHANGED,
        target_user=target,
    ).exists()


def test_last_active_business_admin_cannot_be_deactivated_or_lose_role(client, business_admin):
    client.force_login(business_admin)

    response = client.post(reverse("users:deactivate", args=(business_admin.pk,)))
    assert response.status_code == 302
    business_admin.refresh_from_db()
    assert business_admin.is_active is True

    response = client.post(reverse("users:roles", args=(business_admin.pk,)), {"roles": []})
    assert response.status_code == 200
    assert business_admin.groups.filter(name=SYSTEM_ADMIN_ROLE).exists()


def test_activation_and_deactivation_are_post_only_and_audited(
    client, business_admin, django_user_model
):
    target = django_user_model.objects.create_user(username="target", password="StrongPass!2468")
    client.force_login(business_admin)

    assert client.get(reverse("users:deactivate", args=(target.pk,))).status_code == 405
    assert client.post(reverse("users:deactivate", args=(target.pk,))).status_code == 302
    target.refresh_from_db()
    assert target.is_active is False
    assert client.post(reverse("users:activate", args=(target.pk,))).status_code == 302
    target.refresh_from_db()
    assert target.is_active is True
    event_types = set(
        SecurityAuditEvent.objects.filter(target_user=target).values_list("event_type", flat=True)
    )
    assert SecurityAuditEvent.EventType.USER_DEACTIVATED in event_types
    assert SecurityAuditEvent.EventType.USER_ACTIVATED in event_types


def test_superuser_cannot_be_modified_from_business_interface(
    client, business_admin, django_user_model
):
    superuser = django_user_model.objects.create_superuser(
        username="root-user", password="StrongPass!2468"
    )
    client.force_login(business_admin)

    assert client.get(reverse("users:edit", args=(superuser.pk,))).status_code == 403
    assert client.post(reverse("users:deactivate", args=(superuser.pk,))).status_code == 403


def test_user_list_searches_and_filters_by_status_and_role(
    client, business_admin, django_user_model
):
    advisor = django_user_model.objects.create_user(
        username="advisor-one",
        first_name="Carla",
        email="carla@example.com",
        employee_code="EMP-SEARCH",
    )
    advisor.groups.add(Group.objects.get(name=SALES_ADVISOR_ROLE))
    django_user_model.objects.create_user(username="inactive-user", is_active=False)
    client.force_login(business_admin)

    response = client.get(
        reverse("users:list"),
        {"q": "EMP-SEARCH", "active": "true", "role": SALES_ADVISOR_ROLE},
    )

    assert response.status_code == 200
    assert list(response.context["users"]) == [advisor]


def test_user_management_forms_render_for_authorized_admin(
    client, business_admin, django_user_model
):
    target = django_user_model.objects.create_user(username="forms-target")
    client.force_login(business_admin)

    assert client.get(reverse("users:create")).status_code == 200
    assert client.get(reverse("users:edit", args=(target.pk,))).status_code == 200
    assert client.get(reverse("users:roles", args=(target.pk,))).status_code == 200
