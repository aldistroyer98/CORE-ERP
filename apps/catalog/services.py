from apps.common.master_data import save_master_form, set_master_active

from .models import Brand, Product, ProductCategory, UnitOfMeasure

CATEGORY_AUDIT_FIELDS = ("code", "name", "description", "parent", "is_active")
BRAND_AUDIT_FIELDS = ("code", "name", "description", "is_active")
UNIT_AUDIT_FIELDS = ("code", "name", "symbol", "allows_decimal", "description", "is_active")
PRODUCT_AUDIT_FIELDS = (
    "code",
    "manufacturer_code",
    "name",
    "description",
    "product_type",
    "category",
    "brand",
    "stock_uom",
    "tracking_mode",
    "requires_expiry_control",
    "requires_quality_inspection",
    "requires_cold_chain",
    "minimum_storage_temperature_c",
    "maximum_storage_temperature_c",
    "shelf_life_days",
    "regulatory_registration",
    "is_active",
)


def save_category(*, form, actor, request=None):
    return save_master_form(
        form=form, actor=actor, audit_fields=CATEGORY_AUDIT_FIELDS, request=request
    )


def save_brand(*, form, actor, request=None):
    return save_master_form(
        form=form, actor=actor, audit_fields=BRAND_AUDIT_FIELDS, request=request
    )


def save_unit(*, form, actor, request=None):
    return save_master_form(form=form, actor=actor, audit_fields=UNIT_AUDIT_FIELDS, request=request)


def save_product(*, form, actor, request=None):
    return save_master_form(
        form=form, actor=actor, audit_fields=PRODUCT_AUDIT_FIELDS, request=request
    )


def set_category_active(*, pk, active, actor, request=None):
    return set_master_active(
        model=ProductCategory,
        pk=pk,
        active=active,
        actor=actor,
        audit_fields=("is_active",),
        request=request,
    )


def set_brand_active(*, pk, active, actor, request=None):
    return set_master_active(
        model=Brand,
        pk=pk,
        active=active,
        actor=actor,
        audit_fields=("is_active",),
        request=request,
    )


def set_unit_active(*, pk, active, actor, request=None):
    return set_master_active(
        model=UnitOfMeasure,
        pk=pk,
        active=active,
        actor=actor,
        audit_fields=("is_active",),
        request=request,
    )


def set_product_active(*, pk, active, actor, request=None):
    return set_master_active(
        model=Product,
        pk=pk,
        active=active,
        actor=actor,
        audit_fields=("is_active",),
        request=request,
    )
