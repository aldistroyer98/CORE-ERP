from django.db.models import Q
from django.urls import reverse_lazy

from apps.common.crud import (
    MasterActiveView,
    MasterCreateView,
    MasterDetailView,
    MasterListView,
    MasterUpdateView,
)
from apps.users.constants import SALES_ADVISOR_ROLE

from .forms import BrandForm, ProductCategoryForm, ProductForm, UnitOfMeasureForm
from .models import Brand, Product, ProductCategory, UnitOfMeasure
from .services import (
    save_brand,
    save_category,
    save_product,
    save_unit,
    set_brand_active,
    set_category_active,
    set_product_active,
    set_unit_active,
)


class SimpleCatalogListView(MasterListView):
    filter_field_names = ("code", "name")

    def get_queryset(self):
        queryset = self.model.objects.all()
        search = self.request.GET.get("q", "").strip()
        if search:
            query = Q()
            for field in self.filter_field_names:
                query |= Q(**{f"{field}__icontains": search})
            queryset = queryset.filter(query)
        active = self.request.GET.get("active", "")
        if active in {"true", "false"}:
            queryset = queryset.filter(is_active=active == "true")
        return queryset

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context["filters"] = {
            "q": self.request.GET.get("q", ""),
            "active": self.request.GET.get("active", ""),
        }
        return context


class CategoryListView(SimpleCatalogListView):
    permission_required = "catalog.view_productcategory"
    model = ProductCategory
    template_name = "catalog/category_list.html"
    context_object_name = "categories"


class CategoryCreateView(MasterCreateView):
    permission_required = "catalog.add_productcategory"
    form_class = ProductCategoryForm
    template_name = "master_data/form.html"
    success_url = reverse_lazy("catalog:category-list")
    success_message = "Categoría creada correctamente."
    extra_context = {
        "page_title": "Crear categoría",
        "submit_label": "Crear categoría",
        "back_url_name": "catalog:category-list",
    }

    def save_form(self, form):
        return save_category(form=form, actor=self.request.user, request=self.request)


class CategoryUpdateView(MasterUpdateView):
    model = ProductCategory
    permission_required = "catalog.change_productcategory"
    form_class = ProductCategoryForm
    template_name = "master_data/form.html"
    success_url = reverse_lazy("catalog:category-list")
    success_message = "Categoría actualizada correctamente."
    extra_context = {
        "page_title": "Editar categoría",
        "submit_label": "Guardar cambios",
        "back_url_name": "catalog:category-list",
    }

    def save_form(self, form):
        return save_category(form=form, actor=self.request.user, request=self.request)


class CategoryActiveView(MasterActiveView):
    permission_required = "catalog.change_productcategory"
    model = ProductCategory
    redirect_name = "catalog:category-list"
    set_active_service = staticmethod(set_category_active)


class CategoryDeactivateView(CategoryActiveView):
    active = False


class BrandListView(SimpleCatalogListView):
    permission_required = "catalog.view_brand"
    model = Brand
    template_name = "catalog/brand_list.html"
    context_object_name = "brands"


class BrandCreateView(MasterCreateView):
    permission_required = "catalog.add_brand"
    form_class = BrandForm
    template_name = "master_data/form.html"
    success_url = reverse_lazy("catalog:brand-list")
    success_message = "Marca creada correctamente."
    extra_context = {
        "page_title": "Crear marca",
        "submit_label": "Crear marca",
        "back_url_name": "catalog:brand-list",
    }

    def save_form(self, form):
        return save_brand(form=form, actor=self.request.user, request=self.request)


class BrandUpdateView(MasterUpdateView):
    model = Brand
    permission_required = "catalog.change_brand"
    form_class = BrandForm
    template_name = "master_data/form.html"
    success_url = reverse_lazy("catalog:brand-list")
    success_message = "Marca actualizada correctamente."
    extra_context = {
        "page_title": "Editar marca",
        "submit_label": "Guardar cambios",
        "back_url_name": "catalog:brand-list",
    }

    def save_form(self, form):
        return save_brand(form=form, actor=self.request.user, request=self.request)


class BrandActiveView(MasterActiveView):
    permission_required = "catalog.change_brand"
    model = Brand
    redirect_name = "catalog:brand-list"
    set_active_service = staticmethod(set_brand_active)


class BrandDeactivateView(BrandActiveView):
    active = False


class UnitListView(SimpleCatalogListView):
    permission_required = "catalog.view_unitofmeasure"
    model = UnitOfMeasure
    template_name = "catalog/unit_list.html"
    context_object_name = "units"


class UnitCreateView(MasterCreateView):
    permission_required = "catalog.add_unitofmeasure"
    form_class = UnitOfMeasureForm
    template_name = "master_data/form.html"
    success_url = reverse_lazy("catalog:unit-list")
    success_message = "Unidad de medida creada correctamente."
    extra_context = {
        "page_title": "Crear unidad de medida",
        "submit_label": "Crear unidad",
        "back_url_name": "catalog:unit-list",
    }

    def save_form(self, form):
        return save_unit(form=form, actor=self.request.user, request=self.request)


class UnitUpdateView(MasterUpdateView):
    model = UnitOfMeasure
    permission_required = "catalog.change_unitofmeasure"
    form_class = UnitOfMeasureForm
    template_name = "master_data/form.html"
    success_url = reverse_lazy("catalog:unit-list")
    success_message = "Unidad de medida actualizada correctamente."
    extra_context = {
        "page_title": "Editar unidad de medida",
        "submit_label": "Guardar cambios",
        "back_url_name": "catalog:unit-list",
    }

    def save_form(self, form):
        return save_unit(form=form, actor=self.request.user, request=self.request)


class UnitActiveView(MasterActiveView):
    permission_required = "catalog.change_unitofmeasure"
    model = UnitOfMeasure
    redirect_name = "catalog:unit-list"
    set_active_service = staticmethod(set_unit_active)


class UnitDeactivateView(UnitActiveView):
    active = False


class ProductListView(MasterListView):
    permission_required = "catalog.view_product"
    model = Product
    template_name = "catalog/product_list.html"
    context_object_name = "products"

    def get_queryset(self):
        queryset = Product.objects.select_related("category", "brand", "stock_uom")
        if self.request.user.groups.filter(name=SALES_ADVISOR_ROLE).exists() and not (
            self.request.user.has_perm("catalog.change_product")
        ):
            queryset = queryset.filter(is_active=True)
        search = self.request.GET.get("q", "").strip()
        if search:
            queryset = queryset.filter(
                Q(code__icontains=search)
                | Q(manufacturer_code__icontains=search)
                | Q(name__icontains=search)
            )
        mappings = {
            "product_type": "product_type",
            "category": "category_id",
            "brand": "brand_id",
            "tracking_mode": "tracking_mode",
        }
        for parameter, field in mappings.items():
            value = self.request.GET.get(parameter, "")
            if value:
                queryset = queryset.filter(**{field: value})
        active = self.request.GET.get("active", "")
        if active in {"true", "false"}:
            queryset = queryset.filter(is_active=active == "true")
        return queryset.order_by("code")

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "categories": ProductCategory.objects.order_by("name"),
                "brands": Brand.objects.order_by("name"),
                "product_types": Product.ProductType.choices,
                "tracking_modes": Product.TrackingMode.choices,
                "filters": self.request.GET,
            }
        )
        return context


class ProductCreateView(MasterCreateView):
    permission_required = "catalog.add_product"
    form_class = ProductForm
    template_name = "master_data/form.html"
    success_url = reverse_lazy("catalog:product-list")
    success_message = "Producto creado correctamente."
    extra_context = {
        "page_title": "Crear producto",
        "submit_label": "Crear producto",
        "back_url_name": "catalog:product-list",
    }

    def save_form(self, form):
        return save_product(form=form, actor=self.request.user, request=self.request)


class ProductUpdateView(MasterUpdateView):
    model = Product
    permission_required = "catalog.change_product"
    form_class = ProductForm
    template_name = "master_data/form.html"
    success_url = reverse_lazy("catalog:product-list")
    success_message = "Producto actualizado correctamente."
    extra_context = {
        "page_title": "Editar producto",
        "submit_label": "Guardar cambios",
        "back_url_name": "catalog:product-list",
    }

    def save_form(self, form):
        return save_product(form=form, actor=self.request.user, request=self.request)


class ProductDetailView(MasterDetailView):
    permission_required = "catalog.view_product"
    model = Product
    template_name = "catalog/product_detail.html"
    context_object_name = "product"

    def get_queryset(self):
        queryset = Product.objects.select_related(
            "category", "brand", "stock_uom", "created_by", "updated_by"
        )
        if self.request.user.groups.filter(name=SALES_ADVISOR_ROLE).exists() and not (
            self.request.user.has_perm("catalog.change_product")
        ):
            queryset = queryset.filter(is_active=True)
        return queryset


class ProductActiveView(MasterActiveView):
    permission_required = "catalog.change_product"
    model = Product
    redirect_name = "catalog:product-list"
    set_active_service = staticmethod(set_product_active)


class ProductDeactivateView(ProductActiveView):
    active = False
