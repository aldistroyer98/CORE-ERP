import logging
from collections.abc import Mapping
from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import HttpRequest

from .models import SecurityAuditEvent

logger = logging.getLogger(__name__)

SENSITIVE_FRAGMENTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "cookie",
    "authorization",
    "credential",
    "session",
)
MAX_METADATA_KEYS = 20
MAX_METADATA_VALUE_LENGTH = 300


def _sanitize_value(value: Any, *, depth: int) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:MAX_METADATA_VALUE_LENGTH]
    if depth >= 2:
        return f"<{type(value).__name__}>"
    if isinstance(value, Mapping):
        return _sanitize_mapping(value, depth=depth + 1)
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, depth=depth + 1) for item in value[:20]]
    return f"<{type(value).__name__}>"


def _sanitize_mapping(metadata: Mapping[str, Any], *, depth: int) -> dict[str, Any]:
    sanitized: dict[str, Any] = {}
    for raw_key, value in list(metadata.items())[:MAX_METADATA_KEYS]:
        key = str(raw_key)[:80]
        if any(fragment in key.lower() for fragment in SENSITIVE_FRAGMENTS):
            continue
        sanitized[key] = _sanitize_value(value, depth=depth)
    return sanitized


def sanitize_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Keep a small primitive allow-set while dropping credential-like keys."""
    if not metadata:
        return {}
    return _sanitize_mapping(metadata, depth=0)


FULFILLMENT_FORBIDDEN_FRAGMENTS = (
    "address",
    "direccion",
    "dirección",
    "postal",
    "binary",
    "file_content",
    "request.post",
)
_OMITTED_FULFILLMENT_VALUE = object()


def _scrub_fulfillment_value(value: Any):
    if isinstance(value, Mapping):
        scrubbed = {}
        for raw_key, nested_value in value.items():
            key = str(raw_key)
            if any(fragment in key.lower() for fragment in FULFILLMENT_FORBIDDEN_FRAGMENTS):
                continue
            safe_value = _scrub_fulfillment_value(nested_value)
            if safe_value is not _OMITTED_FULFILLMENT_VALUE:
                scrubbed[key] = safe_value
        return scrubbed
    if isinstance(value, (list, tuple)):
        return [
            safe_value
            for item in value
            if (safe_value := _scrub_fulfillment_value(item)) is not _OMITTED_FULFILLMENT_VALUE
        ]
    if isinstance(value, (bytes, bytearray, memoryview)) or hasattr(value, "read"):
        return _OMITTED_FULFILLMENT_VALUE
    return value


def sanitize_fulfillment_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Allow only compact operational references, never addresses or binary payloads."""
    if not metadata:
        return {}
    safe_source = _scrub_fulfillment_value(metadata)
    return sanitize_metadata(safe_source)


def request_context(request: HttpRequest | None) -> dict[str, str | None]:
    if request is None:
        return {"ip_address": None, "user_agent": ""}
    return {
        "ip_address": request.META.get("REMOTE_ADDR") or None,
        "user_agent": request.META.get("HTTP_USER_AGENT", "")[:255],
    }


def record_security_event(
    event_type: str,
    *,
    request: HttpRequest | None = None,
    actor=None,
    target_user=None,
    metadata: Mapping[str, Any] | None = None,
) -> SecurityAuditEvent | None:
    """Best-effort audit persistence that never breaks the protected operation."""
    user_model = get_user_model()
    safe_actor = actor if isinstance(actor, user_model) and actor.pk else None
    safe_target = target_user if isinstance(target_user, user_model) and target_user.pk else None
    try:
        with transaction.atomic():
            return SecurityAuditEvent.objects.create(
                event_type=event_type,
                actor=safe_actor,
                target_user=safe_target,
                metadata=sanitize_metadata(metadata),
                **request_context(request),
            )
    except Exception:  # audit must not invalidate authentication or user operations
        logger.warning("No se pudo registrar un evento de auditoría de seguridad.")
        return None


def record_master_data_event(
    action: str,
    *,
    actor=None,
    instance,
    changes: Mapping[str, Any] | None = None,
    metadata: Mapping[str, Any] | None = None,
    request: HttpRequest | None = None,
):
    """Persist an immutable, sanitized master-data event using an isolated savepoint."""
    from .models import MasterDataAuditEvent

    user_model = get_user_model()
    safe_actor = actor if isinstance(actor, user_model) and actor.pk else None
    event_metadata = dict(metadata or {})
    event_metadata.update(request_context(request))
    try:
        with transaction.atomic():
            return MasterDataAuditEvent.objects.create(
                action=action,
                actor=safe_actor,
                entity_type=instance._meta.label,
                object_id=str(instance.pk),
                object_repr=str(instance)[:255],
                changes=sanitize_metadata(changes),
                metadata=sanitize_metadata(event_metadata),
            )
    except Exception:
        logger.warning("No se pudo registrar un evento de auditoría de datos maestros.")
        return None


def record_inventory_event(
    event_type: str,
    *,
    movement,
    actor=None,
    metadata: Mapping[str, Any] | None = None,
):
    """Persist a sanitized inventory action without duplicating ledger content."""
    from .models import InventoryAuditEvent

    user_model = get_user_model()
    safe_actor = actor if isinstance(actor, user_model) and actor.pk else None
    try:
        with transaction.atomic():
            return InventoryAuditEvent.objects.create(
                event_type=event_type,
                actor=safe_actor,
                movement=movement,
                metadata=sanitize_metadata(metadata),
            )
    except Exception:
        logger.warning("No se pudo registrar un evento de auditoría de inventario.")
        return None


def record_traceability_event(
    event_type: str,
    *,
    actor=None,
    batch=None,
    serial_number=None,
    inspection=None,
    metadata: Mapping[str, Any] | None = None,
):
    """Persist an immutable, sanitized traceability or quality event."""
    from .models import TraceabilityAuditEvent

    user_model = get_user_model()
    safe_actor = actor if isinstance(actor, user_model) and actor.pk else None
    try:
        with transaction.atomic():
            return TraceabilityAuditEvent.objects.create(
                event_type=event_type,
                actor=safe_actor,
                batch=batch,
                serial_number=serial_number,
                inspection=inspection,
                metadata=sanitize_metadata(metadata),
            )
    except Exception:
        logger.exception("No se pudo registrar un evento de auditoría de trazabilidad.")
        return None


def record_commercial_request_event(
    event_type: str,
    *,
    commercial_request,
    actor=None,
    metadata: Mapping[str, Any] | None = None,
):
    """Persist a required immutable event for the commercial workflow."""
    from .models import CommercialRequestAuditEvent

    user_model = get_user_model()
    safe_actor = actor if isinstance(actor, user_model) and actor.pk else None
    return CommercialRequestAuditEvent.objects.create(
        event_type=event_type,
        actor=safe_actor,
        commercial_request=commercial_request,
        request_version=commercial_request.version,
        metadata=sanitize_metadata(metadata),
    )


def record_reservation_event(
    event_type: str,
    *,
    commercial_request,
    reservation=None,
    actor=None,
    metadata: Mapping[str, Any] | None = None,
):
    """Persist a required, sanitized reservation audit event."""
    from .models import ReservationAuditEvent

    user_model = get_user_model()
    safe_actor = actor if isinstance(actor, user_model) and actor.pk else None
    return ReservationAuditEvent.objects.create(
        event_type=event_type,
        actor=safe_actor,
        reservation=reservation,
        commercial_request=commercial_request,
        metadata=sanitize_metadata(metadata),
    )


def record_fulfillment_event(
    *,
    event_type: str,
    actor=None,
    fulfillment_order=None,
    picking_list=None,
    shipment=None,
    warehouse=None,
    metadata: Mapping[str, Any] | None = None,
):
    """Persist mandatory fulfillment/access audit in the caller transaction."""
    from .models import FulfillmentAuditEvent

    user_model = get_user_model()
    safe_actor = actor if isinstance(actor, user_model) and actor.pk else None
    return FulfillmentAuditEvent.objects.create(
        event_type=event_type,
        actor=safe_actor,
        fulfillment_order=fulfillment_order,
        picking_list=picking_list,
        shipment=shipment,
        warehouse=warehouse,
        metadata=sanitize_fulfillment_metadata(metadata),
    )
