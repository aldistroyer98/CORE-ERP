from io import StringIO

import pytest
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from apps.audit.admin import InventoryAuditEventAdmin
from apps.audit.models import InventoryAuditEvent
from apps.audit.services import record_inventory_event
from apps.inventory.admin import StockBalanceAdmin, StockLedgerEntryAdmin
from apps.inventory.models import StockBalance, StockLedgerEntry, StockMovement
from apps.inventory.services import post_stock_movement

pytestmark = pytest.mark.django_db


def test_integrity_command_succeeds_and_supports_product_filter(
    movement_factory,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
):
    movement = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    post_stock_movement(movement, inventory_actor)
    output = StringIO()

    call_command("verify_inventory_integrity", stdout=output)
    call_command(
        "verify_inventory_integrity", product=inventory_product.code.lower(), stdout=output
    )

    assert "Integridad de inventario correcta" in output.getvalue()


def test_integrity_command_detects_deliberate_balance_mismatch(
    movement_factory, inventory_actor, inventory_warehouse
):
    movement = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    post_stock_movement(movement, inventory_actor)
    StockBalance.objects.update(physical_quantity=99)

    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_inventory_integrity", stderr=StringIO())


def test_integrity_command_rejects_unknown_product():
    with pytest.raises(CommandError, match="No existe"):
        call_command("verify_inventory_integrity", product="NO-EXISTE")


def test_inventory_audit_is_sanitized_immutable_and_filterable(
    client, inventory_actor, movement_factory, inventory_warehouse
):
    movement = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    event = record_inventory_event(
        InventoryAuditEvent.EventType.MOVEMENT_CREATED,
        movement=movement,
        actor=inventory_actor,
        metadata={"password": "never", "result": "draft"},
    )
    assert event.metadata == {"result": "draft"}
    event.metadata = {"changed": True}
    with pytest.raises(ValidationError, match="inmutables"):
        event.save()
    with pytest.raises(ValidationError, match="inmutables"):
        InventoryAuditEvent.objects.filter(pk=event.pk).update(metadata={})
    with pytest.raises(ValidationError, match="inmutables"):
        InventoryAuditEvent.objects.filter(pk=event.pk).delete()

    client.force_login(inventory_actor)
    today = timezone.localdate().isoformat()
    response = client.get(
        reverse("audit:inventory-list"),
        {
            "event_type": event.event_type,
            "actor": inventory_actor.username,
            "movement": movement.display_id,
            "date_from": today,
            "date_to": today,
        },
    )
    assert response.status_code == 200
    assert list(response.context["events"]) == [event]


def test_inventory_admins_are_read_only(rf):
    request = rf.get("/admin/")
    audit_admin = InventoryAuditEventAdmin(InventoryAuditEvent, admin.site)
    balance_admin = StockBalanceAdmin(StockBalance, admin.site)
    ledger_admin = StockLedgerEntryAdmin(StockLedgerEntry, admin.site)
    for model_admin in (audit_admin, balance_admin, ledger_admin):
        assert model_admin.has_add_permission(request) is False
        assert model_admin.has_change_permission(request) is False
        assert model_admin.has_delete_permission(request) is False
