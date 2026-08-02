from decimal import Decimal
from typing import Any

from django.db import models, transaction

from apps.audit.models import MasterDataAuditEvent
from apps.audit.services import record_master_data_event


def safe_value(instance: models.Model, field_name: str) -> Any:
    field = instance._meta.get_field(field_name)
    value = getattr(instance, field_name)
    if isinstance(field, models.ForeignKey):
        return None if value is None else {"id": value.pk, "text": str(value)[:200]}
    if isinstance(value, Decimal):
        return str(value)
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    return str(value)[:300]


def audit_changes(instance: models.Model, field_names) -> dict[str, Any]:
    return {name: safe_value(instance, name) for name in field_names}


@transaction.atomic
def save_master_form(*, form, actor, audit_fields, request=None):
    instance = form.save(commit=False)
    created = instance._state.adding
    if created:
        instance.created_by = actor
    instance.updated_by = actor
    instance.full_clean()
    instance.save()
    changed_fields = audit_fields if created else set(form.changed_data).intersection(audit_fields)
    record_master_data_event(
        MasterDataAuditEvent.Action.CREATED if created else MasterDataAuditEvent.Action.UPDATED,
        actor=actor,
        instance=instance,
        changes=audit_changes(instance, changed_fields),
        request=request,
    )
    return instance


@transaction.atomic
def set_master_active(*, model, pk, active: bool, actor, audit_fields, request=None):
    instance = model.objects.select_for_update().get(pk=pk)
    instance.is_active = active
    instance.updated_by = actor
    instance.full_clean()
    instance.save(update_fields=("is_active", "updated_by", "updated_at"))
    record_master_data_event(
        MasterDataAuditEvent.Action.ACTIVATED
        if active
        else MasterDataAuditEvent.Action.DEACTIVATED,
        actor=actor,
        instance=instance,
        changes=audit_changes(instance, audit_fields),
        request=request,
    )
    return instance
