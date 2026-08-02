from django import forms
from django.db.models import Q

from apps.common.forms import BootstrapFormMixin

from .models import Brand, Product, ProductCategory, UnitOfMeasure


class ProductCategoryForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = ProductCategory
        fields = ("code", "name", "description", "parent")

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        queryset = ProductCategory.objects.filter(is_active=True)
        if self.instance.pk:
            queryset = queryset.exclude(pk=self.instance.pk)
            if self.instance.parent_id:
                queryset = ProductCategory.objects.filter(
                    Q(is_active=True) | Q(pk=self.instance.parent_id)
                ).exclude(pk=self.instance.pk)
        self.fields["parent"].queryset = queryset.order_by("code")
        self.apply_bootstrap()


class BrandForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Brand
        fields = ("code", "name", "description")

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.apply_bootstrap()


class UnitOfMeasureForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = UnitOfMeasure
        fields = ("code", "name", "symbol", "allows_decimal", "description")

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.apply_bootstrap()


class ProductForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Product
        fields = (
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
        )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        relations = (
            ("category", ProductCategory, self.instance.category_id),
            ("brand", Brand, self.instance.brand_id),
            ("stock_uom", UnitOfMeasure, self.instance.stock_uom_id),
        )
        for field_name, model, current_id in relations:
            queryset = model.objects.filter(is_active=True)
            if current_id:
                queryset = model.objects.filter(Q(is_active=True) | Q(pk=current_id))
            self.fields[field_name].queryset = queryset.order_by("name")
        self.apply_bootstrap()
