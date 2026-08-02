from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.catalog.models import Product
from apps.common.models import ActorTrackedModel, TimeStampedModel
from apps.customers.models import Customer, CustomerAddress, CustomerContact
from apps.users.constants import SALES_OPERATOR_ROLE, SYSTEM_ADMIN_ROLE


class CommercialRequestQuerySet(models.QuerySet):
    protected_fields = {
        "status",
        "version",
        "submitted_at",
        "submitted_by",
        "review_started_at",
        "review_started_by",
        "approved_at",
        "approved_by",
        "rejected_at",
        "rejected_by",
        "cancelled_at",
        "cancelled_by",
        "customer",
        "delivery_address",
        "customer_contact",
        "sales_advisor",
        "assigned_operator",
        "priority",
        "requested_delivery_date",
        "internal_notes",
        "delivery_instructions",
        "customer_code_snapshot",
        "customer_legal_name_snapshot",
        "customer_document_type_snapshot",
        "customer_document_number_snapshot",
        "address_label_snapshot",
        "address_type_snapshot",
        "address_line_1_snapshot",
        "address_line_2_snapshot",
        "district_snapshot",
        "province_snapshot",
        "department_snapshot",
        "postal_code_snapshot",
        "country_snapshot",
        "reference_snapshot",
        "delivery_contact_name_snapshot",
        "delivery_contact_phone_snapshot",
        "contact_name_snapshot",
        "contact_email_snapshot",
        "contact_phone_snapshot",
        "customer_id",
        "delivery_address_id",
        "customer_contact_id",
        "sales_advisor_id",
        "assigned_operator_id",
        "submitted_by_id",
        "review_started_by_id",
        "approved_by_id",
        "rejected_by_id",
        "cancelled_by_id",
    }

    def update(self, **kwargs):
        if self.protected_fields.intersection(kwargs):
            raise ValidationError("La solicitud comercial solo puede cambiar mediante servicios.")
        return super().update(**kwargs)

    def delete(self):
        raise ValidationError("Las solicitudes comerciales no pueden eliminarse.")


class CommercialRequest(ActorTrackedModel, TimeStampedModel):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Borrador"
        SUBMITTED = "SUBMITTED", "Enviada"
        UNDER_REVIEW = "UNDER_REVIEW", "En revisión"
        OBSERVED = "OBSERVED", "Observada"
        APPROVED = "APPROVED", "Aprobada"
        REJECTED = "REJECTED", "Rechazada"
        CANCELLED = "CANCELLED", "Cancelada"

    class Priority(models.TextChoices):
        LOW = "LOW", "Baja"
        NORMAL = "NORMAL", "Normal"
        HIGH = "HIGH", "Alta"
        URGENT = "URGENT", "Urgente"

    TERMINAL_STATUSES = {Status.APPROVED, Status.REJECTED, Status.CANCELLED}
    EDITABLE_STATUSES = {Status.DRAFT, Status.OBSERVED}
    SNAPSHOT_FIELDS = (
        "customer_code_snapshot",
        "customer_legal_name_snapshot",
        "customer_document_type_snapshot",
        "customer_document_number_snapshot",
        "address_label_snapshot",
        "address_type_snapshot",
        "address_line_1_snapshot",
        "address_line_2_snapshot",
        "district_snapshot",
        "province_snapshot",
        "department_snapshot",
        "postal_code_snapshot",
        "country_snapshot",
        "reference_snapshot",
        "delivery_contact_name_snapshot",
        "delivery_contact_phone_snapshot",
        "contact_name_snapshot",
        "contact_email_snapshot",
        "contact_phone_snapshot",
    )
    TRANSITION_FIELDS = (
        "submitted_at",
        "submitted_by_id",
        "review_started_at",
        "review_started_by_id",
        "approved_at",
        "approved_by_id",
        "rejected_at",
        "rejected_by_id",
        "cancelled_at",
        "cancelled_by_id",
    )
    BUSINESS_FIELDS = (
        "customer_id",
        "delivery_address_id",
        "customer_contact_id",
        "sales_advisor_id",
        "assigned_operator_id",
        "priority",
        "requested_delivery_date",
        "internal_notes",
        "delivery_instructions",
    )

    status = models.CharField(
        "estado", max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    priority = models.CharField(
        "prioridad",
        max_length=10,
        choices=Priority.choices,
        default=Priority.NORMAL,
        db_index=True,
    )
    version = models.PositiveIntegerField("versión", default=1)
    customer = models.ForeignKey(
        Customer,
        verbose_name="cliente",
        related_name="commercial_requests",
        on_delete=models.PROTECT,
    )
    delivery_address = models.ForeignKey(
        CustomerAddress,
        verbose_name="dirección de entrega",
        related_name="commercial_requests",
        on_delete=models.PROTECT,
    )
    customer_contact = models.ForeignKey(
        CustomerContact,
        verbose_name="contacto",
        related_name="commercial_requests",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    sales_advisor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="asesor comercial",
        related_name="commercial_requests_as_advisor",
        on_delete=models.PROTECT,
    )
    assigned_operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="operador asignado",
        related_name="commercial_requests_assigned",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    requested_delivery_date = models.DateField("fecha requerida", db_index=True)
    internal_notes = models.TextField("notas internas", blank=True)
    delivery_instructions = models.TextField("instrucciones de entrega", blank=True)

    customer_code_snapshot = models.CharField(max_length=50, blank=True)
    customer_legal_name_snapshot = models.CharField(max_length=200, blank=True)
    customer_document_type_snapshot = models.CharField(max_length=20, blank=True)
    customer_document_number_snapshot = models.CharField(max_length=30, blank=True)
    address_label_snapshot = models.CharField(max_length=100, blank=True)
    address_type_snapshot = models.CharField(max_length=20, blank=True)
    address_line_1_snapshot = models.CharField(max_length=255, blank=True)
    address_line_2_snapshot = models.CharField(max_length=255, blank=True)
    district_snapshot = models.CharField(max_length=100, blank=True)
    province_snapshot = models.CharField(max_length=100, blank=True)
    department_snapshot = models.CharField(max_length=100, blank=True)
    postal_code_snapshot = models.CharField(max_length=20, blank=True)
    country_snapshot = models.CharField(max_length=100, blank=True)
    reference_snapshot = models.TextField(blank=True)
    delivery_contact_name_snapshot = models.CharField(max_length=200, blank=True)
    delivery_contact_phone_snapshot = models.CharField(max_length=32, blank=True)
    contact_name_snapshot = models.CharField(max_length=301, blank=True)
    contact_email_snapshot = models.EmailField(blank=True)
    contact_phone_snapshot = models.CharField(max_length=32, blank=True)

    submitted_at = models.DateTimeField(null=True, blank=True)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="commercial_requests_submitted",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    review_started_at = models.DateTimeField(null=True, blank=True)
    review_started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="commercial_requests_review_started",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="commercial_requests_approved",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="commercial_requests_rejected",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="commercial_requests_cancelled",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    objects = CommercialRequestQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at", "-pk")
        verbose_name = "solicitud comercial"
        verbose_name_plural = "solicitudes comerciales"
        permissions = [
            ("create_commercial_request", "Puede crear solicitudes comerciales"),
            ("view_own_commercial_request", "Puede consultar solicitudes propias"),
            ("view_all_commercial_requests", "Puede consultar todas las solicitudes"),
            ("view_approved_commercial_requests", "Puede consultar solicitudes aprobadas"),
            ("edit_own_commercial_request", "Puede editar solicitudes propias"),
            ("submit_commercial_request", "Puede enviar solicitudes"),
            ("assign_commercial_request", "Puede asignar solicitudes"),
            ("review_commercial_request", "Puede revisar solicitudes"),
            ("approve_commercial_request", "Puede aprobar solicitudes"),
            ("reject_commercial_request", "Puede rechazar solicitudes"),
            ("cancel_commercial_request", "Puede cancelar solicitudes"),
            ("view_commercial_request_availability", "Puede consultar disponibilidad informativa"),
            ("view_commercial_request_audit", "Puede consultar auditoría de solicitudes"),
        ]
        indexes = [
            models.Index(fields=("sales_advisor", "status"), name="orders_req_advisor_status"),
            models.Index(fields=("assigned_operator", "status"), name="orders_req_operator_status"),
            models.Index(fields=("customer", "created_at"), name="orders_req_customer_date"),
            models.Index(
                fields=("priority", "requested_delivery_date"), name="orders_req_priority_date"
            ),
        ]

    def __str__(self) -> str:
        customer_label = self.customer_legal_name_snapshot or (
            str(self.customer) if self.customer_id else "Sin cliente"
        )
        return f"{self.request_number} · {customer_label}"

    @property
    def request_number(self) -> str:
        return f"REQ-{self.pk:08d}" if self.pk else "REQ-NUEVA"

    @property
    def is_terminal(self) -> bool:
        return self.status in self.TERMINAL_STATUSES

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.requested_delivery_date and self.status == self.Status.DRAFT:
            if self.requested_delivery_date < timezone.localdate():
                errors["requested_delivery_date"] = (
                    "La fecha requerida no puede estar en el pasado."
                )
        if (
            self.customer_id
            and not self.customer.is_active
            and self.status
            in {
                self.Status.DRAFT,
                self.Status.OBSERVED,
                self.Status.SUBMITTED,
            }
            and not getattr(self, "_workflow_write", False)
        ):
            errors["customer"] = "El cliente debe estar activo."
        if self.delivery_address_id:
            if self.delivery_address.customer_id != self.customer_id:
                errors["delivery_address"] = "La dirección no pertenece al cliente."
            if (
                not self.delivery_address.is_active
                and self.status in self.EDITABLE_STATUSES
                and not getattr(self, "_workflow_write", False)
            ):
                errors["delivery_address"] = "La dirección debe estar activa."
            if self.delivery_address.address_type not in {
                CustomerAddress.AddressType.DELIVERY,
                CustomerAddress.AddressType.BOTH,
            }:
                errors["delivery_address"] = "La dirección debe admitir entregas."
        if self.customer_contact_id:
            if self.customer_contact.customer_id != self.customer_id:
                errors["customer_contact"] = "El contacto no pertenece al cliente."
            if (
                not self.customer_contact.is_active
                and self.status in self.EDITABLE_STATUSES
                and not getattr(self, "_workflow_write", False)
            ):
                errors["customer_contact"] = "El contacto debe estar activo."
        if self.sales_advisor_id and not self.sales_advisor.is_active:
            errors["sales_advisor"] = "El asesor debe estar activo."
        if self.assigned_operator_id:
            valid_role = (
                self.assigned_operator.is_superuser
                or self.assigned_operator.groups.filter(
                    name__in=(SALES_OPERATOR_ROLE, SYSTEM_ADMIN_ROLE)
                ).exists()
            )
            if not self.assigned_operator.is_active or not valid_role:
                errors["assigned_operator"] = (
                    "El operador debe estar activo y tener un rol autorizado."
                )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:
        if self.pk:
            persisted = (
                type(self)
                .objects.filter(pk=self.pk)
                .values(
                    "status",
                    "version",
                    *self.SNAPSHOT_FIELDS,
                    *self.TRANSITION_FIELDS,
                    *self.BUSINESS_FIELDS,
                )
                .first()
            )
            if persisted:
                if persisted["status"] in self.TERMINAL_STATUSES and not getattr(
                    self, "_workflow_write", False
                ):
                    raise ValidationError("Las solicitudes terminales son inmutables.")
                if persisted["status"] != self.status and not getattr(
                    self, "_workflow_write", False
                ):
                    raise ValidationError("El estado solo puede cambiar mediante el workflow.")
                if persisted["version"] != self.version and not getattr(
                    self, "_service_write", False
                ):
                    raise ValidationError("La versión solo puede cambiar mediante servicios.")
                if any(
                    persisted[field] != getattr(self, field)
                    for field in (*self.SNAPSHOT_FIELDS, *self.TRANSITION_FIELDS)
                ) and not getattr(self, "_workflow_write", False):
                    raise ValidationError("Los snapshots y marcas de transición están protegidos.")
                if any(
                    persisted[field] != getattr(self, field) for field in self.BUSINESS_FIELDS
                ) and not getattr(self, "_service_write", False):
                    raise ValidationError("La solicitud solo puede editarse mediante servicios.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Las solicitudes comerciales no pueden eliminarse.")


class CommercialRequestLineQuerySet(models.QuerySet):
    def update(self, **kwargs):
        if self.exclude(request__status__in=CommercialRequest.EDITABLE_STATUSES).exists():
            raise ValidationError("Las líneas de solicitudes congeladas son inmutables.")
        if {
            "product_code_snapshot",
            "product_name_snapshot",
            "uom_code_snapshot",
            "uom_name_snapshot",
        }.intersection(kwargs):
            raise ValidationError("Los snapshots de producto solo cambian mediante el workflow.")
        return super().update(**kwargs)

    def delete(self):
        if self.exclude(request__status__in=CommercialRequest.EDITABLE_STATUSES).exists():
            raise ValidationError("Las líneas de solicitudes congeladas no pueden eliminarse.")
        return super().delete()


class CommercialRequestLine(TimeStampedModel):
    request = models.ForeignKey(CommercialRequest, related_name="lines", on_delete=models.PROTECT)
    line_number = models.PositiveIntegerField("línea")
    product = models.ForeignKey(
        Product, related_name="commercial_request_lines", on_delete=models.PROTECT
    )
    requested_quantity = models.DecimalField("cantidad solicitada", max_digits=20, decimal_places=6)
    notes = models.TextField("notas", blank=True)
    product_code_snapshot = models.CharField(max_length=50, blank=True)
    product_name_snapshot = models.CharField(max_length=200, blank=True)
    uom_code_snapshot = models.CharField(max_length=20, blank=True)
    uom_name_snapshot = models.CharField(max_length=100, blank=True)
    objects = CommercialRequestLineQuerySet.as_manager()

    class Meta:
        ordering = ("line_number", "pk")
        verbose_name = "línea de solicitud comercial"
        verbose_name_plural = "líneas de solicitudes comerciales"
        constraints = [
            models.UniqueConstraint(
                fields=("request", "product"), name="orders_line_request_product_uniq"
            ),
            models.UniqueConstraint(
                fields=("request", "line_number"), name="orders_line_request_number_uniq"
            ),
            models.CheckConstraint(
                condition=Q(requested_quantity__gt=0), name="orders_line_quantity_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.request.request_number} · línea {self.line_number}"

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.requested_quantity is not None and self.requested_quantity <= 0:
            errors["requested_quantity"] = "La cantidad debe ser mayor que cero."
        if (
            self.product_id
            and self.requested_quantity is not None
            and not self.product.stock_uom.allows_decimal
            and self.requested_quantity != self.requested_quantity.to_integral_value()
        ):
            errors["requested_quantity"] = "La unidad no permite cantidades fraccionarias."
        if self.product_id and not self.product.is_active:
            errors["product"] = "El producto debe estar activo."
        if self.request_id and self.request.status not in CommercialRequest.EDITABLE_STATUSES:
            errors["request"] = "La solicitud no admite cambios de líneas."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:
        if self.pk:
            persisted = type(self).objects.select_related("request").get(pk=self.pk)
            if persisted.request.status not in CommercialRequest.EDITABLE_STATUSES:
                raise ValidationError("Las líneas de solicitudes congeladas son inmutables.")
            snapshot_fields = (
                "product_code_snapshot",
                "product_name_snapshot",
                "uom_code_snapshot",
                "uom_name_snapshot",
            )
            if any(getattr(persisted, field) != getattr(self, field) for field in snapshot_fields):
                if not getattr(self, "_snapshot_write", False):
                    raise ValidationError("Los snapshots de producto están protegidos.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.request.status not in CommercialRequest.EDITABLE_STATUSES:
            raise ValidationError("Las líneas de solicitudes congeladas no pueden eliminarse.")
        return super().delete(*args, **kwargs)


class ImmutableCommercialHistoryQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("El historial comercial es inmutable.")

    def delete(self):
        raise ValidationError("El historial comercial es inmutable.")


class CommercialRequestStatusHistory(models.Model):
    request = models.ForeignKey(
        CommercialRequest, related_name="status_history", on_delete=models.PROTECT
    )
    from_status = models.CharField(
        "estado anterior", max_length=20, choices=CommercialRequest.Status.choices, blank=True
    )
    to_status = models.CharField(
        "estado resultante", max_length=20, choices=CommercialRequest.Status.choices
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="commercial_request_status_changes",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    note = models.TextField("nota", blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    request_version = models.PositiveIntegerField("versión resultante")
    metadata = models.JSONField(default=dict, blank=True)
    objects = ImmutableCommercialHistoryQuerySet.as_manager()

    class Meta:
        ordering = ("created_at", "pk")
        verbose_name = "transición de solicitud comercial"
        verbose_name_plural = "historial de solicitudes comerciales"
        indexes = [models.Index(fields=("request", "created_at"), name="orders_hist_request_date")]
        constraints = [
            models.UniqueConstraint(
                fields=("request", "request_version"), name="orders_history_request_version_uniq"
            )
        ]

    def __str__(self) -> str:
        return f"{self.request.request_number} · {self.from_status or '—'} → {self.to_status}"

    def save(self, *args, **kwargs) -> None:
        if self.pk:
            raise ValidationError("El historial comercial es inmutable.")
        from apps.audit.services import sanitize_metadata

        self.metadata = sanitize_metadata(self.metadata)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("El historial comercial es inmutable.")

    def clean(self) -> None:
        super().clean()
        if (
            self.to_status
            in {
                CommercialRequest.Status.OBSERVED,
                CommercialRequest.Status.REJECTED,
                CommercialRequest.Status.CANCELLED,
            }
            and not self.note.strip()
        ):
            raise ValidationError({"note": "Esta transición requiere un motivo."})
