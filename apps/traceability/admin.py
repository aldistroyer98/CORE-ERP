from django.contrib import admin

from apps.audit.models import TraceabilityAuditEvent
from apps.audit.services import record_traceability_event

from .models import Batch, QualityInspection, SerialNumber


class TraceableIdentityAdmin(admin.ModelAdmin):
    readonly_identity_fields: tuple[str, ...] = ()

    def get_readonly_fields(self, request, obj=None):
        fields = ("created_at", "updated_at", "created_by", "updated_by")
        if obj and obj._has_history():
            fields += self.readonly_identity_fields
        return fields

    def has_delete_permission(self, request, obj=None) -> bool:
        return bool(obj and not obj._has_history())

    def save_model(self, request, obj, form, change) -> None:
        created = not obj.pk
        if created:
            obj.created_by = request.user
        obj.updated_by = request.user
        obj.full_clean()
        super().save_model(request, obj, form, change)
        if isinstance(obj, Batch):
            event_type = (
                TraceabilityAuditEvent.EventType.BATCH_CREATED
                if created
                else TraceabilityAuditEvent.EventType.BATCH_UPDATED
            )
            record_traceability_event(event_type, actor=request.user, batch=obj)
        else:
            event_type = (
                TraceabilityAuditEvent.EventType.SERIAL_CREATED
                if created
                else TraceabilityAuditEvent.EventType.SERIAL_UPDATED
            )
            record_traceability_event(event_type, actor=request.user, serial_number=obj)


@admin.register(Batch)
class BatchAdmin(TraceableIdentityAdmin):
    list_display = ("code", "product", "manufacturing_date", "expiry_date", "is_active")
    list_filter = ("is_active", "expiry_date", "product__category")
    search_fields = ("code", "product__code", "product__name")
    autocomplete_fields = ("product",)
    readonly_identity_fields = ("product", "code")


@admin.register(SerialNumber)
class SerialNumberAdmin(TraceableIdentityAdmin):
    list_display = ("serial_number", "product", "is_active", "has_stock")
    list_filter = ("is_active", "product__category")
    search_fields = ("serial_number", "manufacturer_serial", "product__code", "product__name")
    autocomplete_fields = ("product",)
    readonly_identity_fields = ("product", "serial_number")


@admin.register(QualityInspection)
class QualityInspectionAdmin(admin.ModelAdmin):
    list_display = (
        "inspection_number",
        "batch",
        "serial_number",
        "decision",
        "quantity",
        "status",
        "posted_by",
    )
    list_filter = ("status", "decision", "source_quality_status", "posted_at")
    search_fields = ("id", "batch__code", "serial_number__serial_number", "reason")
    readonly_fields = (
        "status",
        "inspected_at",
        "inspected_by",
        "posted_at",
        "posted_by",
        "generated_movement",
        "created_at",
        "updated_at",
        "created_by",
        "updated_by",
    )

    def has_change_permission(self, request, obj=None) -> bool:
        return obj is None or obj.status == QualityInspection.Status.DRAFT

    def has_delete_permission(self, request, obj=None) -> bool:
        return bool(obj and obj.status == QualityInspection.Status.DRAFT)

    def save_model(self, request, obj, form, change) -> None:
        created = not obj.pk
        if created:
            obj.created_by = request.user
        obj.updated_by = request.user
        obj.full_clean()
        super().save_model(request, obj, form, change)
        record_traceability_event(
            (
                TraceabilityAuditEvent.EventType.INSPECTION_CREATED
                if created
                else TraceabilityAuditEvent.EventType.INSPECTION_UPDATED
            ),
            actor=request.user,
            batch=obj.batch,
            serial_number=obj.serial_number,
            inspection=obj,
        )
