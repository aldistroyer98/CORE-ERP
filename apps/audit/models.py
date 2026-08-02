import json

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class ImmutableAuditQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Los eventos de auditoría son inmutables.")

    def delete(self):
        raise ValidationError("Los eventos de auditoría son inmutables.")


class SecurityAuditEvent(models.Model):
    class EventType(models.TextChoices):
        LOGIN_SUCCEEDED = "LOGIN_SUCCEEDED", "Inicio de sesión correcto"
        LOGIN_FAILED = "LOGIN_FAILED", "Inicio de sesión fallido"
        LOGOUT = "LOGOUT", "Cierre de sesión"
        USER_CREATED = "USER_CREATED", "Usuario creado"
        USER_UPDATED = "USER_UPDATED", "Usuario actualizado"
        USER_ACTIVATED = "USER_ACTIVATED", "Usuario activado"
        USER_DEACTIVATED = "USER_DEACTIVATED", "Usuario desactivado"
        ROLES_CHANGED = "ROLES_CHANGED", "Roles modificados"
        PASSWORD_CHANGED = "PASSWORD_CHANGED", "Contraseña modificada"

    created_at = models.DateTimeField("fecha", auto_now_add=True, db_index=True)
    event_type = models.CharField("tipo", max_length=32, choices=EventType.choices, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="actor",
        related_name="security_events_performed",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="usuario objetivo",
        related_name="security_events_received",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    ip_address = models.GenericIPAddressField("dirección IP", null=True, blank=True)
    user_agent = models.CharField("agente de usuario", max_length=255, blank=True)
    metadata = models.JSONField("metadatos", default=dict, blank=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        verbose_name = "evento de auditoría de seguridad"
        verbose_name_plural = "eventos de auditoría de seguridad"

    def __str__(self) -> str:
        return f"{self.get_event_type_display()} · {self.created_at:%Y-%m-%d %H:%M:%S}"

    @property
    def metadata_display(self) -> str:
        return json.dumps(self.metadata, ensure_ascii=False, indent=2, sort_keys=True)


class MasterDataAuditEvent(models.Model):
    class Action(models.TextChoices):
        CREATED = "CREATED", "Creado"
        UPDATED = "UPDATED", "Actualizado"
        ACTIVATED = "ACTIVATED", "Activado"
        DEACTIVATED = "DEACTIVATED", "Desactivado"
        PRIMARY_CONTACT_CHANGED = "PRIMARY_CONTACT_CHANGED", "Contacto principal modificado"
        PRIMARY_ADDRESS_CHANGED = "PRIMARY_ADDRESS_CHANGED", "Dirección principal modificada"

    created_at = models.DateTimeField("fecha", auto_now_add=True, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="actor",
        related_name="master_data_events_performed",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    action = models.CharField("acción", max_length=32, choices=Action.choices, db_index=True)
    entity_type = models.CharField("entidad", max_length=100, db_index=True)
    object_id = models.CharField("identificador", max_length=64)
    object_repr = models.CharField("representación", max_length=255)
    changes = models.JSONField("cambios", default=dict, blank=True)
    metadata = models.JSONField("metadatos", default=dict, blank=True)
    objects = ImmutableAuditQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at", "-pk")
        verbose_name = "evento de auditoría de datos maestros"
        verbose_name_plural = "eventos de auditoría de datos maestros"
        permissions = [
            ("view_master_data_audit", "Puede consultar la auditoría de datos maestros"),
        ]

    def __str__(self) -> str:
        return f"{self.get_action_display()} · {self.entity_type} · {self.object_repr}"

    def save(self, *args, **kwargs) -> None:
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Los eventos de auditoría son inmutables.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Los eventos de auditoría son inmutables.")

    @property
    def changes_display(self) -> str:
        return json.dumps(self.changes, ensure_ascii=False, indent=2, sort_keys=True)

    @property
    def metadata_display(self) -> str:
        return json.dumps(self.metadata, ensure_ascii=False, indent=2, sort_keys=True)


class InventoryAuditEvent(models.Model):
    class EventType(models.TextChoices):
        MOVEMENT_CREATED = "MOVEMENT_CREATED", "Movimiento creado"
        MOVEMENT_UPDATED = "MOVEMENT_UPDATED", "Movimiento actualizado"
        MOVEMENT_POSTED = "MOVEMENT_POSTED", "Movimiento publicado"
        MOVEMENT_REVERSED = "MOVEMENT_REVERSED", "Movimiento revertido"
        POSTING_REJECTED = "POSTING_REJECTED", "Publicación rechazada"
        REVERSAL_REJECTED = "REVERSAL_REJECTED", "Reversión rechazada"

    created_at = models.DateTimeField("fecha", auto_now_add=True, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="actor",
        related_name="inventory_audit_events",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    event_type = models.CharField("evento", max_length=32, choices=EventType.choices, db_index=True)
    movement = models.ForeignKey(
        "inventory.StockMovement",
        verbose_name="movimiento",
        related_name="audit_events",
        on_delete=models.PROTECT,
    )
    metadata = models.JSONField("metadatos", default=dict, blank=True)
    objects = ImmutableAuditQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at", "-pk")
        verbose_name = "evento de auditoría de inventario"
        verbose_name_plural = "eventos de auditoría de inventario"
        indexes = [
            models.Index(fields=("movement", "event_type"), name="audit_inventory_mov_event_idx")
        ]

    def __str__(self) -> str:
        return f"{self.get_event_type_display()} · {self.movement.display_id}"

    def save(self, *args, **kwargs) -> None:
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Los eventos de auditoría son inmutables.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Los eventos de auditoría son inmutables.")

    @property
    def metadata_display(self) -> str:
        return json.dumps(self.metadata, ensure_ascii=False, indent=2, sort_keys=True)


class TraceabilityAuditEvent(models.Model):
    class EventType(models.TextChoices):
        BATCH_CREATED = "BATCH_CREATED", "Lote creado"
        BATCH_UPDATED = "BATCH_UPDATED", "Lote actualizado"
        BATCH_DEACTIVATED = "BATCH_DEACTIVATED", "Lote desactivado"
        SERIAL_CREATED = "SERIAL_CREATED", "Serie creada"
        SERIAL_UPDATED = "SERIAL_UPDATED", "Serie actualizada"
        SERIAL_DEACTIVATED = "SERIAL_DEACTIVATED", "Serie desactivada"
        INSPECTION_CREATED = "INSPECTION_CREATED", "Inspección creada"
        INSPECTION_UPDATED = "INSPECTION_UPDATED", "Inspección actualizada"
        INSPECTION_POSTED = "INSPECTION_POSTED", "Inspección publicada"
        INSPECTION_REVERSED = "INSPECTION_REVERSED", "Inspección revertida"
        INSPECTION_REJECTED = "INSPECTION_REJECTED", "Inspección rechazada"
        EXPIRY_SCAN_COMPLETED = "EXPIRY_SCAN_COMPLETED", "Escaneo de vencidos completado"
        EXPIRY_PROCESS_COMPLETED = (
            "EXPIRY_PROCESS_COMPLETED",
            "Procesamiento de vencidos completado",
        )
        FEFO_PREVIEWED = "FEFO_PREVIEWED", "Sugerencia FEFO consultada"

    created_at = models.DateTimeField("fecha", auto_now_add=True, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="actor",
        related_name="traceability_audit_events",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    event_type = models.CharField("evento", max_length=40, choices=EventType.choices, db_index=True)
    batch = models.ForeignKey(
        "traceability.Batch",
        verbose_name="lote",
        related_name="traceability_audit_events",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    serial_number = models.ForeignKey(
        "traceability.SerialNumber",
        verbose_name="número de serie",
        related_name="traceability_audit_events",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    inspection = models.ForeignKey(
        "traceability.QualityInspection",
        verbose_name="inspección",
        related_name="traceability_audit_events",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    metadata = models.JSONField("metadatos", default=dict, blank=True)
    objects = ImmutableAuditQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at", "-pk")
        verbose_name = "evento de auditoría de trazabilidad"
        verbose_name_plural = "eventos de auditoría de trazabilidad"
        indexes = [
            models.Index(fields=("event_type", "created_at"), name="audit_trace_event_date_idx"),
            models.Index(fields=("batch", "event_type"), name="audit_trace_batch_event_idx"),
            models.Index(
                fields=("serial_number", "event_type"), name="audit_trace_serial_event_idx"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_event_type_display()} · {self.created_at:%Y-%m-%d %H:%M:%S}"

    def save(self, *args, **kwargs) -> None:
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Los eventos de auditoría son inmutables.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Los eventos de auditoría son inmutables.")

    @property
    def metadata_display(self) -> str:
        return json.dumps(self.metadata, ensure_ascii=False, indent=2, sort_keys=True)


class CommercialRequestAuditEvent(models.Model):
    class EventType(models.TextChoices):
        REQUEST_CREATED = "REQUEST_CREATED", "Solicitud creada"
        REQUEST_UPDATED = "REQUEST_UPDATED", "Solicitud actualizada"
        REQUEST_SUBMITTED = "REQUEST_SUBMITTED", "Solicitud enviada"
        REQUEST_ASSIGNED = "REQUEST_ASSIGNED", "Solicitud asignada"
        REVIEW_STARTED = "REVIEW_STARTED", "Revisión iniciada"
        REQUEST_OBSERVED = "REQUEST_OBSERVED", "Solicitud observada"
        REQUEST_RESUBMITTED = "REQUEST_RESUBMITTED", "Solicitud reenviada"
        REQUEST_APPROVED = "REQUEST_APPROVED", "Solicitud aprobada"
        REQUEST_REJECTED = "REQUEST_REJECTED", "Solicitud rechazada"
        REQUEST_CANCELLED = "REQUEST_CANCELLED", "Solicitud cancelada"
        STALE_UPDATE_REJECTED = "STALE_UPDATE_REJECTED", "Actualización obsoleta rechazada"
        TRANSITION_REJECTED = "TRANSITION_REJECTED", "Transición rechazada"
        AVAILABILITY_VIEWED = "AVAILABILITY_VIEWED", "Disponibilidad consultada"

    created_at = models.DateTimeField("fecha", auto_now_add=True, db_index=True)
    event_type = models.CharField("evento", max_length=40, choices=EventType.choices, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="actor",
        related_name="commercial_request_audit_events",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    commercial_request = models.ForeignKey(
        "orders.CommercialRequest",
        verbose_name="solicitud comercial",
        related_name="audit_events",
        on_delete=models.PROTECT,
    )
    request_version = models.PositiveIntegerField("versión observada")
    metadata = models.JSONField("metadatos", default=dict, blank=True)
    objects = ImmutableAuditQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at", "-pk")
        verbose_name = "evento de auditoría de solicitud comercial"
        verbose_name_plural = "eventos de auditoría de solicitudes comerciales"
        indexes = [
            models.Index(
                fields=("commercial_request", "created_at"),
                name="audit_order_request_date_idx",
            ),
            models.Index(fields=("event_type", "created_at"), name="audit_order_event_date_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.get_event_type_display()} · {self.commercial_request.request_number}"

    def save(self, *args, **kwargs) -> None:
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Los eventos de auditoría son inmutables.")
        from .services import sanitize_metadata

        self.metadata = sanitize_metadata(self.metadata)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Los eventos de auditoría son inmutables.")

    @property
    def metadata_display(self) -> str:
        return json.dumps(self.metadata, ensure_ascii=False, indent=2, sort_keys=True)


class ReservationAuditEvent(models.Model):
    class EventType(models.TextChoices):
        RESERVATION_PREVIEWED = "RESERVATION_PREVIEWED", "Propuesta consultada"
        RESERVATION_CREATED = "RESERVATION_CREATED", "Reserva creada"
        RESERVATION_PARTIALLY_CREATED = (
            "RESERVATION_PARTIALLY_CREATED",
            "Reserva parcial creada",
        )
        RESERVATION_COMPLETED = "RESERVATION_COMPLETED", "Reserva completada"
        RESERVATION_TOPPED_UP = "RESERVATION_TOPPED_UP", "Reserva ampliada"
        RESERVATION_RELEASED = "RESERVATION_RELEASED", "Reserva liberada"
        RESERVATION_CANCELLED = "RESERVATION_CANCELLED", "Reserva cancelada"
        RESERVATION_EXPIRED = "RESERVATION_EXPIRED", "Reserva vencida"
        RESERVATION_REJECTED = "RESERVATION_REJECTED", "Reserva rechazada"
        RESERVATION_STALE_VERSION_REJECTED = (
            "RESERVATION_STALE_VERSION_REJECTED",
            "Versión de reserva obsoleta",
        )

    created_at = models.DateTimeField("fecha", auto_now_add=True, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="actor",
        related_name="reservation_audit_events",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    event_type = models.CharField("evento", max_length=48, choices=EventType.choices, db_index=True)
    reservation = models.ForeignKey(
        "reservations.StockReservation",
        verbose_name="reserva",
        related_name="audit_events",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    commercial_request = models.ForeignKey(
        "orders.CommercialRequest",
        verbose_name="solicitud comercial",
        related_name="reservation_audit_events",
        on_delete=models.PROTECT,
    )
    metadata = models.JSONField("metadatos", default=dict, blank=True)
    objects = ImmutableAuditQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at", "-pk")
        verbose_name = "evento de auditoría de reserva"
        verbose_name_plural = "eventos de auditoría de reservas"
        indexes = [
            models.Index(fields=("event_type", "created_at"), name="audit_reserv_event_date"),
            models.Index(
                fields=("commercial_request", "created_at"), name="audit_reserv_request_date"
            ),
            models.Index(fields=("reservation", "created_at"), name="audit_reserv_res_date"),
        ]

    def __str__(self) -> str:
        return f"{self.get_event_type_display()} · {self.commercial_request.request_number}"

    def save(self, *args, **kwargs) -> None:
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Los eventos de auditoría son inmutables.")
        from .services import sanitize_metadata

        self.metadata = sanitize_metadata(self.metadata)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Los eventos de auditoría son inmutables.")

    @property
    def metadata_display(self) -> str:
        return json.dumps(self.metadata, ensure_ascii=False, indent=2, sort_keys=True)


class FulfillmentAuditEvent(models.Model):
    class EventType(models.TextChoices):
        WAREHOUSE_ACCESS_GRANTED = "WAREHOUSE_ACCESS_GRANTED", "Acceso a almacén otorgado"
        WAREHOUSE_ACCESS_CHANGED = "WAREHOUSE_ACCESS_CHANGED", "Acceso a almacén modificado"
        WAREHOUSE_ACCESS_REVOKED = "WAREHOUSE_ACCESS_REVOKED", "Acceso a almacén revocado"
        FULFILLMENT_RELEASED = "FULFILLMENT_RELEASED", "Solicitud liberada a almacén"
        FULFILLMENT_RELEASE_REJECTED = (
            "FULFILLMENT_RELEASE_REJECTED",
            "Liberación a almacén rechazada",
        )
        PICKING_WAVE_CREATED = "PICKING_WAVE_CREATED", "Ola de picking creada"
        PICKING_ASSIGNED = "PICKING_ASSIGNED", "Picking asignado"
        PICKING_STARTED = "PICKING_STARTED", "Picking iniciado"
        ITEM_PICKED = "ITEM_PICKED", "Producto recogido"
        PICKING_DISCREPANCY_REPORTED = (
            "PICKING_DISCREPANCY_REPORTED",
            "Discrepancia de picking registrada",
        )
        PICKING_COMPLETED = "PICKING_COMPLETED", "Picking completado"
        PICKING_VERIFIED = "PICKING_VERIFIED", "Picking verificado"
        PACKAGE_CREATED = "PACKAGE_CREATED", "Paquete creado"
        PACKAGE_ITEM_ADDED = "PACKAGE_ITEM_ADDED", "Producto embalado"
        PACKAGE_ITEM_REMOVED = "PACKAGE_ITEM_REMOVED", "Producto retirado del paquete"
        PACKAGE_SEALED = "PACKAGE_SEALED", "Paquete sellado"
        PACKAGE_REOPENED = "PACKAGE_REOPENED", "Paquete reabierto"
        PACKING_COMPLETED = "PACKING_COMPLETED", "Embalaje completado"
        SHIPMENT_CREATED = "SHIPMENT_CREATED", "Despacho creado"
        SHIPMENT_READY = "SHIPMENT_READY", "Despacho preparado"
        SHIPMENT_DISPATCHED = "SHIPMENT_DISPATCHED", "Despacho confirmado"
        SHIPMENT_PARTIALLY_DISPATCHED = (
            "SHIPMENT_PARTIALLY_DISPATCHED",
            "Despacho parcial confirmado",
        )
        SHIPMENT_DISPATCH_REJECTED = (
            "SHIPMENT_DISPATCH_REJECTED",
            "Confirmación de despacho rechazada",
        )
        RESERVATION_CONSUMED = "RESERVATION_CONSUMED", "Reserva consumida"
        DELIVERY_CONFIRMED = "DELIVERY_CONFIRMED", "Entrega confirmada"
        DELIVERY_EVIDENCE_UPLOADED = (
            "DELIVERY_EVIDENCE_UPLOADED",
            "Evidencia de entrega cargada",
        )
        FULFILLMENT_CLOSED = "FULFILLMENT_CLOSED", "Fulfillment cerrado"
        FULFILLMENT_CANCELLED = "FULFILLMENT_CANCELLED", "Fulfillment cancelado"
        STALE_VERSION_REJECTED = "STALE_VERSION_REJECTED", "Versión obsoleta rechazada"

    created_at = models.DateTimeField("fecha", auto_now_add=True, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="actor",
        related_name="fulfillment_audit_events",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    event_type = models.CharField("evento", max_length=48, choices=EventType.choices, db_index=True)
    fulfillment_order = models.ForeignKey(
        "fulfillment.FulfillmentOrder",
        related_name="audit_events",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    picking_list = models.ForeignKey(
        "fulfillment.PickingList",
        related_name="audit_events",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    shipment = models.ForeignKey(
        "shipping.Shipment",
        related_name="audit_events",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    warehouse = models.ForeignKey(
        "warehouses.Warehouse",
        related_name="fulfillment_audit_events",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    metadata = models.JSONField("metadatos", default=dict, blank=True)
    objects = ImmutableAuditQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at", "-pk")
        verbose_name = "evento de auditoría de fulfillment"
        verbose_name_plural = "eventos de auditoría de fulfillment"
        indexes = [
            models.Index(fields=("event_type", "created_at"), name="audit_ful_event_date"),
            models.Index(fields=("fulfillment_order", "created_at"), name="audit_ful_order_date"),
            models.Index(fields=("picking_list", "created_at"), name="audit_ful_pick_date"),
            models.Index(fields=("shipment", "created_at"), name="audit_ful_ship_date"),
            models.Index(fields=("warehouse", "created_at"), name="audit_ful_wh_date"),
        ]

    def __str__(self) -> str:
        return f"{self.get_event_type_display()} · {self.created_at:%Y-%m-%d %H:%M:%S}"

    def save(self, *args, **kwargs) -> None:
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Los eventos de auditoría son inmutables.")
        from .services import sanitize_fulfillment_metadata

        self.metadata = sanitize_fulfillment_metadata(self.metadata)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Los eventos de auditoría son inmutables.")

    @property
    def metadata_display(self) -> str:
        return json.dumps(self.metadata, ensure_ascii=False, indent=2, sort_keys=True)
