import re

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Lower

from apps.common.models import ActivatableModel, ActorTrackedModel, TimeStampedModel
from apps.common.normalization import normalize_code, normalize_document, normalize_spaces


class Customer(ActivatableModel, ActorTrackedModel, TimeStampedModel):
    class DocumentType(models.TextChoices):
        RUC = "RUC", "RUC"
        DNI = "DNI", "DNI"
        CE = "CE", "Carné de extranjería"
        PASSPORT = "PASSPORT", "Pasaporte"
        OTHER = "OTHER", "Otro"

    class CustomerType(models.TextChoices):
        PRIVATE = "PRIVATE", "Privado"
        PUBLIC = "PUBLIC", "Público"
        DISTRIBUTOR = "DISTRIBUTOR", "Distribuidor"
        OTHER = "OTHER", "Otro"

    code = models.CharField("código", max_length=50)
    document_type = models.CharField(
        "tipo de documento", max_length=20, choices=DocumentType.choices, db_index=True
    )
    document_number = models.CharField("número de documento", max_length=30)
    legal_name = models.CharField("razón social", max_length=200, db_index=True)
    trade_name = models.CharField("nombre comercial", max_length=200, blank=True)
    customer_type = models.CharField(
        "tipo de cliente", max_length=20, choices=CustomerType.choices, db_index=True
    )
    phone = models.CharField("teléfono", max_length=32, blank=True)
    email = models.EmailField("correo electrónico", blank=True)
    notes = models.TextField("notas", blank=True)

    class Meta:
        ordering = ("legal_name", "code")
        verbose_name = "cliente"
        verbose_name_plural = "clientes"
        constraints = [
            models.UniqueConstraint(Lower("code"), name="customers_customer_code_ci_uniq"),
            models.UniqueConstraint(
                fields=("document_type", "document_number"),
                name="customers_document_type_number_uniq",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.code} · {self.legal_name}"

    def clean(self) -> None:
        self.code = normalize_code(self.code)
        self.document_number = normalize_document(self.document_number)
        self.legal_name = normalize_spaces(self.legal_name)
        self.trade_name = normalize_spaces(self.trade_name)
        self.email = self.email.strip().lower()
        super().clean()
        value = normalize_document(self.document_number)
        if self.document_type == self.DocumentType.RUC and not re.fullmatch(r"\d{11}", value):
            raise ValidationError(
                {"document_number": "El RUC debe contener exactamente 11 dígitos."}
            )
        if self.document_type == self.DocumentType.DNI and not re.fullmatch(r"\d{8}", value):
            raise ValidationError(
                {"document_number": "El DNI debe contener exactamente 8 dígitos."}
            )
        if self.document_type not in {
            self.DocumentType.RUC,
            self.DocumentType.DNI,
        } and not re.fullmatch(r"[A-Z0-9][A-Z0-9\-./]{2,29}", value):
            raise ValidationError(
                {
                    "document_number": (
                        "El documento debe usar entre 3 y 30 caracteres alfanuméricos válidos."
                    )
                }
            )

    def save(self, *args, **kwargs) -> None:
        self.code = normalize_code(self.code)
        self.document_number = normalize_document(self.document_number)
        self.legal_name = normalize_spaces(self.legal_name)
        self.trade_name = normalize_spaces(self.trade_name)
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)


class CustomerContact(ActivatableModel, ActorTrackedModel, TimeStampedModel):
    customer = models.ForeignKey(
        Customer,
        verbose_name="cliente",
        related_name="contacts",
        on_delete=models.PROTECT,
    )
    first_name = models.CharField("nombres", max_length=150)
    last_name = models.CharField("apellidos", max_length=150)
    job_title = models.CharField("cargo", max_length=150, blank=True)
    email = models.EmailField("correo electrónico", blank=True)
    phone = models.CharField("teléfono", max_length=32, blank=True)
    mobile = models.CharField("celular", max_length=32, blank=True)
    is_primary = models.BooleanField("contacto principal", default=False)

    class Meta:
        ordering = ("customer", "last_name", "first_name")
        verbose_name = "contacto de cliente"
        verbose_name_plural = "contactos de clientes"
        constraints = [
            models.UniqueConstraint(
                fields=("customer",),
                condition=models.Q(is_primary=True, is_active=True),
                name="customers_one_active_primary_contact",
            ),
            models.CheckConstraint(
                condition=models.Q(is_active=True) | models.Q(is_primary=False),
                name="customers_inactive_contact_not_primary",
            ),
            models.CheckConstraint(
                condition=~models.Q(email="") | ~models.Q(phone="") | ~models.Q(mobile=""),
                name="customers_contact_has_channel",
            ),
        ]

    def __str__(self) -> str:
        return normalize_spaces(f"{self.first_name} {self.last_name}")

    def get_constraints(self):
        constraints = super().get_constraints()
        if not getattr(self, "_defer_primary_constraint", False):
            return constraints
        return [
            (
                model,
                [item for item in items if item.name != "customers_one_active_primary_contact"],
            )
            for model, items in constraints
        ]

    def clean(self) -> None:
        self.first_name = normalize_spaces(self.first_name)
        self.last_name = normalize_spaces(self.last_name)
        self.job_title = normalize_spaces(self.job_title)
        self.email = self.email.strip().lower()
        super().clean()
        if not any((self.email.strip(), self.phone.strip(), self.mobile.strip())):
            raise ValidationError("El contacto debe tener correo, teléfono o celular.")
        if self.is_primary and not self.is_active:
            raise ValidationError({"is_primary": "Un contacto inactivo no puede ser principal."})

    def save(self, *args, **kwargs) -> None:
        self.first_name = normalize_spaces(self.first_name)
        self.last_name = normalize_spaces(self.last_name)
        self.job_title = normalize_spaces(self.job_title)
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)


class CustomerAddress(ActivatableModel, ActorTrackedModel, TimeStampedModel):
    class AddressType(models.TextChoices):
        DELIVERY = "DELIVERY", "Entrega"
        BILLING = "BILLING", "Facturación"
        BOTH = "BOTH", "Entrega y facturación"

    customer = models.ForeignKey(
        Customer,
        verbose_name="cliente",
        related_name="addresses",
        on_delete=models.PROTECT,
    )
    label = models.CharField("etiqueta", max_length=100)
    address_type = models.CharField(
        "tipo de dirección", max_length=20, choices=AddressType.choices, db_index=True
    )
    address_line_1 = models.CharField("dirección", max_length=255)
    address_line_2 = models.CharField("dirección adicional", max_length=255, blank=True)
    district = models.CharField("distrito", max_length=100)
    province = models.CharField("provincia", max_length=100)
    department = models.CharField("departamento", max_length=100)
    postal_code = models.CharField("código postal", max_length=20, blank=True)
    country = models.CharField("país", max_length=100, default="Perú")
    reference = models.TextField("referencia", blank=True)
    contact_name = models.CharField("persona de contacto", max_length=200, blank=True)
    contact_phone = models.CharField("teléfono de contacto", max_length=32, blank=True)
    latitude = models.DecimalField("latitud", max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(
        "longitud", max_digits=9, decimal_places=6, null=True, blank=True
    )
    is_primary_delivery = models.BooleanField("dirección principal de entrega", default=False)

    class Meta:
        ordering = ("customer", "label")
        verbose_name = "dirección de cliente"
        verbose_name_plural = "direcciones de clientes"
        constraints = [
            models.UniqueConstraint(
                fields=("customer",),
                condition=models.Q(is_primary_delivery=True, is_active=True),
                name="customers_one_active_primary_address",
            ),
            models.CheckConstraint(
                condition=models.Q(is_active=True) | models.Q(is_primary_delivery=False),
                name="customers_inactive_address_not_primary",
            ),
            models.CheckConstraint(
                condition=~models.Q(address_type="BILLING") | models.Q(is_primary_delivery=False),
                name="customers_billing_not_primary_delivery",
            ),
            models.CheckConstraint(
                condition=models.Q(latitude__isnull=True)
                | (models.Q(latitude__gte=-90) & models.Q(latitude__lte=90)),
                name="customers_address_latitude_range",
            ),
            models.CheckConstraint(
                condition=models.Q(longitude__isnull=True)
                | (models.Q(longitude__gte=-180) & models.Q(longitude__lte=180)),
                name="customers_address_longitude_range",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.label} · {self.address_line_1}"

    def get_constraints(self):
        constraints = super().get_constraints()
        if not getattr(self, "_defer_primary_constraint", False):
            return constraints
        return [
            (
                model,
                [item for item in items if item.name != "customers_one_active_primary_address"],
            )
            for model, items in constraints
        ]

    def clean(self) -> None:
        self.label = normalize_spaces(self.label)
        self.address_line_1 = normalize_spaces(self.address_line_1)
        self.address_line_2 = normalize_spaces(self.address_line_2)
        self.district = normalize_spaces(self.district)
        self.province = normalize_spaces(self.province)
        self.department = normalize_spaces(self.department)
        self.country = normalize_spaces(self.country) or "Perú"
        self.contact_name = normalize_spaces(self.contact_name)
        super().clean()
        errors: dict[str, str] = {}
        if self.is_primary_delivery and not self.is_active:
            errors["is_primary_delivery"] = "Una dirección inactiva no puede ser principal."
        if self.is_primary_delivery and self.address_type == self.AddressType.BILLING:
            errors["is_primary_delivery"] = (
                "Una dirección de facturación no puede ser principal de entrega."
            )
        if self.latitude is not None and not -90 <= self.latitude <= 90:
            errors["latitude"] = "La latitud debe estar entre -90 y 90."
        if self.longitude is not None and not -180 <= self.longitude <= 180:
            errors["longitude"] = "La longitud debe estar entre -180 y 180."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:
        self.label = normalize_spaces(self.label)
        self.address_line_1 = normalize_spaces(self.address_line_1)
        self.address_line_2 = normalize_spaces(self.address_line_2)
        self.district = normalize_spaces(self.district)
        self.province = normalize_spaces(self.province)
        self.department = normalize_spaces(self.department)
        self.country = normalize_spaces(self.country) or "Perú"
        self.contact_name = normalize_spaces(self.contact_name)
        super().save(*args, **kwargs)
