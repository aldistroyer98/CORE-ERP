from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.inventory.forms import StockMovementForm
from apps.inventory.models import StockBalance, StockMovement
from apps.traceability.models import Batch, QualityInspection, QualityStatus, SerialNumber
from apps.users.constants import (
    AUDITOR_ROLE,
    QUALITY_ROLE,
    SALES_ADVISOR_ROLE,
    SALES_OPERATOR_ROLE,
    SYSTEM_ADMIN_ROLE,
    WAREHOUSE_MANAGER_ROLE,
    WAREHOUSE_OPERATOR_ROLE,
)
from apps.warehouses.models import WarehouseUserAccess

pytestmark = pytest.mark.django_db


def role_user(django_user_model, role, username, *, warehouse=None, access_level=None):
    call_command("sync_roles", verbosity=0)
    user = django_user_model.objects.create_user(username=username, password="StrongPass!2468")
    user.groups.add(Group.objects.get(name=role))
    if warehouse is not None:
        access = WarehouseUserAccess(
            user=user,
            warehouse=warehouse,
            access_level=access_level,
            created_by=user,
            updated_by=user,
        )
        access.full_clean()
        access._warehouse_access_service_write = True
        access.save()
    return user


def batch_payload(product, code="WEB-LOT"):
    return {
        "product": product.pk,
        "code": code,
        "manufacturing_date": timezone.localdate().isoformat(),
        "expiry_date": (timezone.localdate() + timedelta(days=200)).isoformat(),
        "received_at": "",
        "supplier_reference": "",
        "certificate_reference": "",
        "notes": "",
    }


def serial_payload(product, number="WEB-SN"):
    return {
        "product": product.pk,
        "serial_number": number,
        "manufacturer_serial": "",
        "manufacturing_date": "",
        "notes": "",
    }


def inspection_payload(batch, warehouse, quantity="1"):
    return {
        "batch": batch.pk,
        "serial_number": "",
        "warehouse": warehouse.pk,
        "location": "",
        "source_quality_status": QualityStatus.QUARANTINE,
        "decision": QualityInspection.Decision.RELEASE,
        "quantity": quantity,
        "reason": "Conforme",
        "notes": "",
    }


@pytest.mark.parametrize(
    "url_name",
    [
        "traceability:dashboard",
        "traceability:batch-list",
        "traceability:serial-list",
        "traceability:inspection-list",
        "traceability:fefo",
        "audit:traceability-list",
    ],
)
def test_traceability_views_redirect_anonymous(client, url_name):
    assert client.get(reverse(url_name)).status_code == 302


def test_advisor_and_sales_operator_have_read_only_lot_visibility(
    client,
    django_user_model,
    batch_product,
    active_batch,
    inventory_warehouse,
):
    released = StockBalance.objects.create(
        product=batch_product,
        warehouse=inventory_warehouse,
        batch=active_batch,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=2,
    )
    hidden = Batch.objects.create(
        product=batch_product,
        code="ONLY-QUARANTINE",
        expiry_date=timezone.localdate() + timedelta(days=100),
    )
    StockBalance.objects.create(
        product=batch_product,
        warehouse=inventory_warehouse,
        batch=hidden,
        quality_status=QualityStatus.QUARANTINE,
        physical_quantity=2,
        blocked_quantity=2,
    )
    for role, username in (
        (SALES_ADVISOR_ROLE, "advisor-trace"),
        (SALES_OPERATOR_ROLE, "sales-trace"),
    ):
        user = role_user(django_user_model, role, username)
        client.force_login(user)
        response = client.get(reverse("traceability:batch-list"))
        assert response.status_code == 200
        assert list(response.context["batches"]) == [active_batch]
        assert response.context["batches"][0].allocatable_total == released.physical_quantity
        assert client.get(reverse("traceability:batch-create")).status_code == 403
        assert client.get(reverse("traceability:serial-list")).status_code == 403
    advisor = role_user(django_user_model, SALES_ADVISOR_ROLE, "advisor-fefo")
    client.force_login(advisor)
    assert client.get(reverse("traceability:fefo")).status_code == 200


def test_warehouse_operator_creates_identities_and_draft_but_cannot_post(
    client,
    django_user_model,
    batch_product,
    serial_product,
    inventory_warehouse,
):
    operator = role_user(
        django_user_model,
        WAREHOUSE_OPERATOR_ROLE,
        "warehouse-trace",
        warehouse=inventory_warehouse,
        access_level=WarehouseUserAccess.AccessLevel.OPERATE,
    )
    client.force_login(operator)
    response = client.post(reverse("traceability:batch-create"), batch_payload(batch_product))
    batch = Batch.objects.get(code="WEB-LOT")
    assert response.status_code == 302
    assert batch.created_by == operator
    response = client.post(reverse("traceability:serial-create"), serial_payload(serial_product))
    assert response.status_code == 302
    assert SerialNumber.objects.get(serial_number="WEB-SN").created_by == operator

    StockBalance.objects.create(
        product=batch_product,
        warehouse=inventory_warehouse,
        batch=batch,
        quality_status=QualityStatus.QUARANTINE,
        physical_quantity=2,
        blocked_quantity=2,
    )
    response = client.post(
        reverse("traceability:inspection-create"),
        inspection_payload(batch, inventory_warehouse),
    )
    inspection = QualityInspection.objects.get(batch=batch)
    assert response.status_code == 302
    assert inspection.status == QualityInspection.Status.DRAFT
    assert (
        client.post(reverse("traceability:inspection-post", args=(inspection.pk,))).status_code
        == 403
    )
    assert "Trazabilidad" in client.get(reverse("common:home")).content.decode()


def test_manager_and_quality_publish_while_auditor_is_read_only(
    client,
    django_user_model,
    active_batch,
    batch_product,
    inventory_warehouse,
):
    StockBalance.objects.create(
        product=batch_product,
        warehouse=inventory_warehouse,
        batch=active_batch,
        quality_status=QualityStatus.QUARANTINE,
        physical_quantity=2,
        blocked_quantity=2,
    )
    inspection = QualityInspection.objects.create(
        batch=active_batch,
        warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.RELEASE,
        quantity=1,
        reason="Conforme",
    )
    manager = role_user(
        django_user_model,
        WAREHOUSE_MANAGER_ROLE,
        "manager-trace",
        warehouse=inventory_warehouse,
        access_level=WarehouseUserAccess.AccessLevel.MANAGE,
    )
    client.force_login(manager)
    assert (
        client.get(reverse("traceability:inspection-post", args=(inspection.pk,))).status_code
        == 405
    )
    assert (
        client.post(reverse("traceability:inspection-post", args=(inspection.pk,))).status_code
        == 302
    )
    inspection.refresh_from_db()
    assert inspection.status == QualityInspection.Status.POSTED
    assert (
        client.post(
            reverse("traceability:inspection-reverse", args=(inspection.pk,)),
            {"reason": "Revisión adicional"},
        ).status_code
        == 302
    )
    inspection.refresh_from_db()
    assert inspection.status == QualityInspection.Status.REVERSED

    quality = role_user(
        django_user_model,
        QUALITY_ROLE,
        "quality-trace",
        warehouse=inventory_warehouse,
        access_level=WarehouseUserAccess.AccessLevel.OPERATE,
    )
    client.force_login(quality)
    assert client.get(reverse("traceability:inspection-list")).status_code == 200
    assert client.get(reverse("audit:traceability-list")).status_code == 200
    assert quality.has_perm("inventory.create_stock_movement") is False

    auditor = role_user(django_user_model, AUDITOR_ROLE, "auditor-trace")
    client.force_login(auditor)
    assert (
        client.get(reverse("traceability:batch-detail", args=(active_batch.pk,))).status_code == 200
    )
    assert client.get(reverse("traceability:serial-list")).status_code == 200
    assert client.get(reverse("traceability:inspection-list")).status_code == 200
    assert client.get(reverse("audit:traceability-list")).status_code == 200
    assert (
        client.get(reverse("traceability:batch-edit", args=(active_batch.pk,))).status_code == 403
    )


def test_admin_filters_pages_and_sensitive_actions_require_post_and_csrf(
    django_user_model,
    batch_product,
    active_batch,
    inventory_warehouse,
):
    admin = role_user(django_user_model, SYSTEM_ADMIN_ROLE, "business-trace-admin")
    client = Client(enforce_csrf_checks=True)
    client.force_login(admin)
    assert (
        client.get(reverse("traceability:batch-list"), {"q": active_batch.code}).status_code == 200
    )
    assert (
        client.get(reverse("traceability:batch-history", args=(active_batch.pk,))).status_code
        == 200
    )
    assert (
        client.get(reverse("traceability:batch-deactivate", args=(active_batch.pk,))).status_code
        == 405
    )
    assert (
        client.post(reverse("traceability:batch-deactivate", args=(active_batch.pk,))).status_code
        == 403
    )
    response = client.get(reverse("traceability:batch-detail", args=(active_batch.pk,)))
    token = response.cookies["csrftoken"].value
    assert (
        client.post(
            reverse("traceability:batch-deactivate", args=(active_batch.pk,)),
            {"csrfmiddlewaretoken": token},
        ).status_code
        == 302
    )
    active_batch.refresh_from_db()
    assert active_batch.is_active is False

    form = StockMovementForm(actor=admin)
    assert StockMovement.MovementType.QUALITY_CHANGE not in dict(
        form.fields["movement_type"].choices
    )
