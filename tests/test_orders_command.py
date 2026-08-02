from datetime import timedelta

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from apps.inventory.models import StockMovement
from apps.orders.models import CommercialRequest
from apps.orders.services import cancel_commercial_request

pytestmark = pytest.mark.django_db


def test_verify_commercial_requests_clean_and_filters(
    order_request_factory, order_customer, capsys
):
    request = order_request_factory()
    call_command("verify_commercial_requests")
    call_command("verify_commercial_requests", request=request.pk)
    call_command("verify_commercial_requests", customer=order_customer[0].code)
    call_command("verify_commercial_requests", status=CommercialRequest.Status.DRAFT)
    output = capsys.readouterr().out
    assert "Integridad de solicitudes comerciales verificada" in output


def test_verify_commercial_requests_detects_corruption_without_repair(
    order_request_factory,
):
    request = order_request_factory()
    request.lines.all().delete()
    table = CommercialRequest._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(
            f'UPDATE "{table}" SET status = %s WHERE id = %s',
            [CommercialRequest.Status.SUBMITTED, request.pk],
        )
    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_commercial_requests", request=request.pk)
    request.refresh_from_db()
    assert request.status == CommercialRequest.Status.SUBMITTED
    assert not request.lines.exists()
    assert request.submitted_at is None


def test_verify_commercial_requests_reports_extended_integrity_failures(
    order_request_factory, order_users
):
    malformed = order_request_factory()
    line = malformed.lines.get()
    request_table = CommercialRequest._meta.db_table
    line_table = line._meta.db_table
    history_table = malformed.status_history.model._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(
            f'UPDATE "{line_table}" SET line_number = 2, requested_quantity = 1.5 WHERE id = %s',
            [line.pk],
        )
        cursor.execute(
            f'UPDATE "{request_table}" SET version = 0, assigned_operator_id = %s WHERE id = %s',
            [order_users["advisor"].pk, malformed.pk],
        )
        cursor.execute(
            f'UPDATE "{history_table}" SET request_version = 99 WHERE request_id = %s',
            [malformed.pk],
        )
    StockMovement.objects.create(
        movement_type=StockMovement.MovementType.RECEIPT,
        reference_number=malformed.request_number,
    )

    no_history = order_request_factory()
    with connection.cursor() as cursor:
        cursor.execute(f'DELETE FROM "{history_table}" WHERE request_id = %s', [no_history.pk])

    cancelled = order_request_factory()
    cancel_commercial_request(
        request_id=cancelled.pk,
        actor=order_users["advisor"],
        expected_version=1,
        note="Cancelación íntegra",
    )
    cancelled.refresh_from_db()
    line.product.is_active = False
    line.product.save()
    with connection.cursor() as cursor:
        cursor.execute(
            f'UPDATE "{history_table}" SET note = %s WHERE request_id = %s',
            ["", cancelled.pk],
        )
        cursor.execute(
            f'UPDATE "{request_table}" SET updated_at = %s WHERE id = %s',
            [cancelled.cancelled_at + timedelta(seconds=2), cancelled.pk],
        )

    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_commercial_requests")
