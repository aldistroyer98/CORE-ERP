import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from apps.inventory.models import StockMovement
from apps.inventory.services import post_stock_movement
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
    user = django_user_model.objects.create_user(username=username)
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


def receipt_payload(product, warehouse):
    return {
        "movement_type": StockMovement.MovementType.RECEIPT,
        "reference_number": "REF-001",
        "external_reference": "",
        "reason": "",
        "notes": "",
        "lines-TOTAL_FORMS": "1",
        "lines-INITIAL_FORMS": "0",
        "lines-MIN_NUM_FORMS": "0",
        "lines-MAX_NUM_FORMS": "1000",
        "lines-0-line_number": "1",
        "lines-0-product": str(product.pk),
        "lines-0-quantity": "10",
        "lines-0-source_warehouse": "",
        "lines-0-source_location": "",
        "lines-0-destination_warehouse": str(warehouse.pk),
        "lines-0-destination_location": "",
        "lines-0-notes": "",
    }


def test_anonymous_inventory_views_redirect(client):
    for name in (
        "inventory:dashboard",
        "inventory:stock-list",
        "inventory:movement-list",
        "inventory:ledger-list",
        "audit:inventory-list",
    ):
        assert client.get(reverse(name)).status_code == 302


@pytest.mark.parametrize(
    ("role", "allowed", "forbidden"),
    [
        (
            SYSTEM_ADMIN_ROLE,
            (
                "inventory:stock-list",
                "inventory:movement-create",
                "inventory:ledger-list",
                "audit:inventory-list",
            ),
            (),
        ),
        (
            SALES_ADVISOR_ROLE,
            ("inventory:stock-list",),
            ("inventory:movement-create", "inventory:ledger-list", "audit:inventory-list"),
        ),
        (
            SALES_OPERATOR_ROLE,
            ("inventory:stock-list",),
            ("inventory:movement-create", "inventory:ledger-list", "audit:inventory-list"),
        ),
        (
            WAREHOUSE_OPERATOR_ROLE,
            ("inventory:stock-list", "inventory:movement-create", "inventory:ledger-list"),
            ("audit:inventory-list",),
        ),
        (
            WAREHOUSE_MANAGER_ROLE,
            (
                "inventory:stock-list",
                "inventory:movement-create",
                "inventory:ledger-list",
                "audit:inventory-list",
            ),
            (),
        ),
        (
            QUALITY_ROLE,
            ("inventory:stock-list", "inventory:ledger-list"),
            ("inventory:movement-create", "audit:inventory-list"),
        ),
        (
            AUDITOR_ROLE,
            ("inventory:stock-list", "inventory:ledger-list", "audit:inventory-list"),
            ("inventory:movement-create",),
        ),
    ],
)
def test_inventory_role_matrix(client, django_user_model, role, allowed, forbidden):
    user = role_user(django_user_model, role, f"inventory-{role[:5]}")
    client.force_login(user)
    for name in allowed:
        assert client.get(reverse(name)).status_code == 200, name
    for name in forbidden:
        assert client.get(reverse(name)).status_code == 403, name


def test_operator_creates_edits_and_posts_receipt_through_interface(
    client,
    django_user_model,
    inventory_product,
    inventory_warehouse,
):
    operator = role_user(
        django_user_model,
        WAREHOUSE_OPERATOR_ROLE,
        "inventory-operator",
        warehouse=inventory_warehouse,
        access_level=WarehouseUserAccess.AccessLevel.OPERATE,
    )
    client.force_login(operator)
    create_response = client.post(
        reverse("inventory:movement-create"),
        receipt_payload(inventory_product, inventory_warehouse),
    )
    movement = StockMovement.objects.get(reference_number="REF-001")
    assert create_response.status_code == 302
    assert movement.created_by == operator
    assert movement.lines.count() == 1

    edit_payload = receipt_payload(inventory_product, inventory_warehouse)
    edit_payload["reference_number"] = "REF-EDITADA"
    edit_payload["lines-INITIAL_FORMS"] = "1"
    edit_payload["lines-0-id"] = str(movement.lines.get().pk)
    assert (
        client.post(
            reverse("inventory:movement-edit", args=(movement.pk,)), edit_payload
        ).status_code
        == 302
    )

    assert client.get(reverse("inventory:movement-post", args=(movement.pk,))).status_code == 405
    post_response = client.post(reverse("inventory:movement-post", args=(movement.pk,)))
    movement.refresh_from_db()
    assert post_response.status_code == 302
    assert movement.status == StockMovement.Status.POSTED
    assert client.get(reverse("inventory:movement-detail", args=(movement.pk,))).status_code == 200
    assert client.get(reverse("inventory:movement-edit", args=(movement.pk,))).status_code == 403
    assert (
        client.post(
            reverse("inventory:movement-reverse", args=(movement.pk,)), {"reason": "No"}
        ).status_code
        == 403
    )


def test_operator_cannot_submit_adjustment_even_when_post_is_tampered(
    client, django_user_model, inventory_product, inventory_warehouse
):
    operator = role_user(
        django_user_model,
        WAREHOUSE_OPERATOR_ROLE,
        "no-adjust-operator",
        warehouse=inventory_warehouse,
        access_level=WarehouseUserAccess.AccessLevel.OPERATE,
    )
    client.force_login(operator)
    payload = receipt_payload(inventory_product, inventory_warehouse)
    payload["movement_type"] = StockMovement.MovementType.ADJUSTMENT_IN
    payload["reason"] = "Intento"
    response = client.post(reverse("inventory:movement-create"), payload)
    assert response.status_code == 400
    assert not StockMovement.objects.exists()


def test_manager_can_post_adjustment_and_reverse(
    client,
    django_user_model,
    inventory_product,
    inventory_warehouse,
):
    manager = role_user(
        django_user_model,
        WAREHOUSE_MANAGER_ROLE,
        "inventory-manager",
        warehouse=inventory_warehouse,
        access_level=WarehouseUserAccess.AccessLevel.MANAGE,
    )
    client.force_login(manager)
    payload = receipt_payload(inventory_product, inventory_warehouse)
    payload["movement_type"] = StockMovement.MovementType.ADJUSTMENT_IN
    payload["reason"] = "Conteo"
    assert client.post(reverse("inventory:movement-create"), payload).status_code == 302
    movement = StockMovement.objects.get()
    assert client.post(reverse("inventory:movement-post", args=(movement.pk,))).status_code == 302
    response = client.post(
        reverse("inventory:movement-reverse", args=(movement.pk,)),
        {"reason": "Corrección del conteo"},
    )
    movement.refresh_from_db()
    assert response.status_code == 302
    assert movement.status == StockMovement.Status.REVERSED
    reversal = movement.reversal
    original_detail = client.get(reverse("inventory:movement-detail", args=(movement.pk,)))
    reversal_detail = client.get(reverse("inventory:movement-detail", args=(reversal.pk,)))
    assert "Revertido por" in original_detail.content.decode()
    assert "Revierte a" in reversal_detail.content.decode()
    assert "Auditoría básica" in reversal_detail.content.decode()


def test_post_and_reverse_are_csrf_protected(
    inventory_actor, movement_factory, inventory_warehouse
):
    movement = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(inventory_actor)
    assert (
        csrf_client.post(reverse("inventory:movement-post", args=(movement.pk,))).status_code == 403
    )
    post_stock_movement(movement, inventory_actor)
    assert (
        csrf_client.post(
            reverse("inventory:movement-reverse", args=(movement.pk,)), {"reason": "Error"}
        ).status_code
        == 403
    )


def test_inventory_filters_and_pagination_context(
    client,
    inventory_actor,
    movement_factory,
    inventory_product,
    inventory_warehouse,
):
    movement = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    post_stock_movement(movement, inventory_actor)
    client.force_login(inventory_actor)
    assert (
        client.get(
            reverse("inventory:stock-list"),
            {
                "q": inventory_product.code,
                "warehouse": inventory_warehouse.pk,
                "positive": "true",
                "order": "quantity",
            },
        ).status_code
        == 200
    )
    assert (
        client.get(
            reverse("inventory:movement-list"),
            {"q": movement.display_id, "movement_type": "RECEIPT", "status": "POSTED"},
        ).status_code
        == 200
    )
    assert (
        client.get(
            reverse("inventory:ledger-list"),
            {"product": inventory_product.pk, "warehouse": inventory_warehouse.pk},
        ).status_code
        == 200
    )
