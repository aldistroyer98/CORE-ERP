from django.db.models import Prefetch, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy

from apps.common.crud import (
    MasterActiveView,
    MasterCreateView,
    MasterDetailView,
    MasterListView,
    MasterUpdateView,
)

from .forms import WarehouseForm, WarehouseLocationForm
from .models import Warehouse, WarehouseLocation
from .services import save_location, save_warehouse, set_location_active, set_warehouse_active


class WarehouseListView(MasterListView):
    permission_required = "warehouses.view_warehouse"
    model = Warehouse
    template_name = "warehouses/warehouse_list.html"
    context_object_name = "warehouses"

    def get_queryset(self):
        queryset = Warehouse.objects.select_related("responsible_user")
        search = self.request.GET.get("q", "").strip()
        if search:
            queryset = queryset.filter(
                Q(code__icontains=search)
                | Q(name__icontains=search)
                | Q(responsible_user__username__icontains=search)
                | Q(responsible_user__first_name__icontains=search)
                | Q(responsible_user__last_name__icontains=search)
            )
        kind = self.request.GET.get("warehouse_kind", "")
        if kind:
            queryset = queryset.filter(warehouse_kind=kind)
        responsible = self.request.GET.get("responsible", "").strip()
        if responsible:
            queryset = queryset.filter(
                Q(responsible_user__username__icontains=responsible)
                | Q(responsible_user__first_name__icontains=responsible)
                | Q(responsible_user__last_name__icontains=responsible)
            )
        active = self.request.GET.get("active", "")
        if active in {"true", "false"}:
            queryset = queryset.filter(is_active=active == "true")
        return queryset.order_by("code")

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context["warehouse_kinds"] = Warehouse.WarehouseKind.choices
        context["filters"] = self.request.GET
        return context


class WarehouseCreateView(MasterCreateView):
    permission_required = "warehouses.add_warehouse"
    form_class = WarehouseForm
    template_name = "master_data/form.html"
    success_url = reverse_lazy("warehouses:list")
    success_message = "Almacén creado correctamente."
    extra_context = {
        "page_title": "Crear almacén",
        "submit_label": "Crear almacén",
        "back_url_name": "warehouses:list",
    }

    def save_form(self, form):
        return save_warehouse(form=form, actor=self.request.user, request=self.request)


class WarehouseUpdateView(MasterUpdateView):
    permission_required = "warehouses.change_warehouse"
    model = Warehouse
    form_class = WarehouseForm
    template_name = "master_data/form.html"
    success_url = reverse_lazy("warehouses:list")
    success_message = "Almacén actualizado correctamente."
    extra_context = {
        "page_title": "Editar almacén",
        "submit_label": "Guardar cambios",
        "back_url_name": "warehouses:list",
    }

    def save_form(self, form):
        return save_warehouse(form=form, actor=self.request.user, request=self.request)


class WarehouseDetailView(MasterDetailView):
    permission_required = "warehouses.view_warehouse"
    model = Warehouse
    template_name = "warehouses/warehouse_detail.html"
    context_object_name = "warehouse"

    def get_queryset(self):
        return Warehouse.objects.select_related(
            "responsible_user", "created_by", "updated_by"
        ).prefetch_related(
            Prefetch("locations", queryset=WarehouseLocation.objects.order_by("code"))
        )


class WarehouseActiveView(MasterActiveView):
    permission_required = "warehouses.change_warehouse"
    model = Warehouse
    redirect_name = "warehouses:list"
    set_active_service = staticmethod(set_warehouse_active)


class WarehouseDeactivateView(WarehouseActiveView):
    active = False


class LocationCreateView(MasterCreateView):
    permission_required = "warehouses.add_warehouselocation"
    form_class = WarehouseLocationForm
    template_name = "master_data/form.html"
    success_message = "Ubicación creada correctamente."
    extra_context = {"page_title": "Crear ubicación", "submit_label": "Crear ubicación"}

    def _load_warehouse(self) -> None:
        self.warehouse = get_object_or_404(Warehouse, pk=self.kwargs["warehouse_pk"])

    def get(self, request, *args, **kwargs):
        self._load_warehouse()
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self._load_warehouse()
        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context["parent_object"] = self.warehouse
        context["back_url"] = reverse("warehouses:detail", args=(self.warehouse.pk,))
        return context

    def get_success_url(self) -> str:
        return reverse("warehouses:detail", args=(self.warehouse.pk,))

    def save_form(self, form):
        return save_location(
            form=form,
            warehouse=self.warehouse,
            actor=self.request.user,
            request=self.request,
        )


class LocationUpdateView(LocationCreateView):
    permission_required = "warehouses.change_warehouselocation"
    success_message = "Ubicación actualizada correctamente."
    extra_context = {"page_title": "Editar ubicación", "submit_label": "Guardar cambios"}

    def _load_warehouse(self) -> None:
        super()._load_warehouse()
        self.object = get_object_or_404(
            WarehouseLocation,
            pk=self.kwargs["pk"],
            warehouse=self.warehouse,
        )

    def get_form_kwargs(self) -> dict:
        kwargs = super().get_form_kwargs()
        kwargs["instance"] = self.object
        return kwargs


class LocationActiveView(MasterActiveView):
    permission_required = "warehouses.change_warehouselocation"
    model = WarehouseLocation
    set_active_service = staticmethod(set_location_active)

    def post(self, request, warehouse_pk: int, pk: int) -> HttpResponse:
        self.warehouse = get_object_or_404(Warehouse, pk=warehouse_pk)
        get_object_or_404(WarehouseLocation, pk=pk, warehouse=self.warehouse)
        return super().post(request, pk)

    def get_redirect_response(self, instance) -> HttpResponse:
        return redirect("warehouses:detail", pk=self.warehouse.pk)


class LocationDeactivateView(LocationActiveView):
    active = False
