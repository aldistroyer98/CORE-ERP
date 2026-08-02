from django.contrib import admin

from apps.audit.models import MasterDataAuditEvent
from apps.audit.services import record_master_data_event
from apps.common.master_data import safe_value


class ProtectedMasterAdmin(admin.ModelAdmin):
    """Technical master-data admin with actor tracking, audit and no deletion."""

    readonly_fields = ("is_active", "created_at", "updated_at", "created_by", "updated_by")

    def has_delete_permission(self, request, obj=None) -> bool:
        return False

    def save_model(self, request, obj, form, change) -> None:
        if not change:
            obj.created_by = request.user
        obj.updated_by = request.user
        obj.full_clean()
        super().save_model(request, obj, form, change)
        record_master_data_event(
            MasterDataAuditEvent.Action.UPDATED if change else MasterDataAuditEvent.Action.CREATED,
            actor=request.user,
            instance=obj,
            changes={field: safe_value(obj, field) for field in form.changed_data},
            request=request,
        )
