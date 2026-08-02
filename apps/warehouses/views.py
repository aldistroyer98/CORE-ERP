from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Prefetch, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.views import View

from apps.common.crud import (
    MasterActiveView,
    MasterCreateView,
    MasterDetailView,
    MasterListView,
    MasterUpdateView,
)
from apps.common.mixins import BusinessPermissionRequiredMixin
from apps.users.models import User

from .forms import (
    UserWarehouseAccessCreateForm,
    WarehouseAccessActiveForm,
    WarehouseAccessCreateForm,
    WarehouseAccessUpdateForm,
    WarehouseForm,
    WarehouseLocationForm,
)
from .models import Warehouse, WarehouseLocation, WarehouseUserAccess
from .policies import visible_warehouses
from .services import (
    create_warehouse_user_access,
    save_location,
    save_warehouse,
    set_location_active,
    set_warehouse_active,
    set_warehouse_user_access_active,
    update_warehouse_user_access,
)


class WarehouseListView(MasterListView):
    permission_required = "warehouses.view_warehouse"
    model = Warehouse
    template_name = "warehouses/warehouse_list.html"
    context_object_name = "warehouses"

    def get_queryset(self):
        queryset = visible_warehouses(self.request.user).select_related("responsible_user")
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

    def _load_object(self) -> None:
        self.object = get_object_or_404(
            visible_warehouses(
                self.request.user,
                minimum_level=WarehouseUserAccess.AccessLevel.MANAGE,
            ),
            pk=self.kwargs["pk"],
        )


class WarehouseDetailView(MasterDetailView):
    permission_required = "warehouses.view_warehouse"
    model = Warehouse
    template_name = "warehouses/warehouse_detail.html"
    context_object_name = "warehouse"

    def get_queryset(self):
        return (
            visible_warehouses(self.request.user)
            .select_related("responsible_user", "created_by", "updated_by")
            .prefetch_related(
                Prefetch("locations", queryset=WarehouseLocation.objects.order_by("code"))
            )
        )


class WarehouseActiveView(MasterActiveView):
    permission_required = "warehouses.change_warehouse"
    model = Warehouse
    redirect_name = "warehouses:list"
    set_active_service = staticmethod(set_warehouse_active)

    def post(self, request, pk: int) -> HttpResponse:
        get_object_or_404(
            visible_warehouses(
                request.user,
                minimum_level=WarehouseUserAccess.AccessLevel.MANAGE,
            ),
            pk=pk,
        )
        return super().post(request, pk)


class WarehouseDeactivateView(WarehouseActiveView):
    active = False


class LocationCreateView(MasterCreateView):
    permission_required = "warehouses.add_warehouselocation"
    form_class = WarehouseLocationForm
    template_name = "master_data/form.html"
    success_message = "Ubicación creada correctamente."
    extra_context = {"page_title": "Crear ubicación", "submit_label": "Crear ubicación"}

    def _load_warehouse(self) -> None:
        self.warehouse = get_object_or_404(
            visible_warehouses(
                self.request.user,
                minimum_level=WarehouseUserAccess.AccessLevel.MANAGE,
            ),
            pk=self.kwargs["warehouse_pk"],
        )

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
        self.warehouse = get_object_or_404(
            visible_warehouses(
                request.user,
                minimum_level=WarehouseUserAccess.AccessLevel.MANAGE,
            ),
            pk=warehouse_pk,
        )
        get_object_or_404(WarehouseLocation, pk=pk, warehouse=self.warehouse)
        return super().post(request, pk)

    def get_redirect_response(self, instance) -> HttpResponse:
        return redirect("warehouses:detail", pk=self.warehouse.pk)


class LocationDeactivateView(LocationActiveView):
    active = False


class WarehouseAccessManagementMixin(BusinessPermissionRequiredMixin):
    permission_required = "warehouses.manage_warehouse_access"

    @staticmethod
    def redirect_for(access: WarehouseUserAccess, return_to: str):
        if return_to == "user":
            return redirect("warehouses:user-access", user_pk=access.user_id)
        return redirect("warehouses:access", pk=access.warehouse_id)


class WarehouseAccessListView(WarehouseAccessManagementMixin, View):
    template_name = "warehouses/warehouse_access_list.html"

    def _load_warehouse(self, pk: int) -> None:
        self.warehouse = get_object_or_404(Warehouse, pk=pk)

    def _context(self, form=None) -> dict:
        return {
            "warehouse": self.warehouse,
            "accesses": self.warehouse.user_accesses.select_related(
                "user", "created_by", "updated_by"
            ).order_by("user__username", "pk"),
            "form": form or WarehouseAccessCreateForm(warehouse=self.warehouse),
            "access_levels": WarehouseUserAccess.AccessLevel.choices,
        }

    def get(self, request, pk: int) -> HttpResponse:
        self._load_warehouse(pk)
        return render(request, self.template_name, self._context())

    def post(self, request, pk: int) -> HttpResponse:
        self._load_warehouse(pk)
        form = WarehouseAccessCreateForm(request.POST, warehouse=self.warehouse)
        if form.is_valid():
            try:
                create_warehouse_user_access(
                    actor=request.user,
                    user_id=form.cleaned_data["user"].pk,
                    warehouse_id=self.warehouse.pk,
                    access_level=form.cleaned_data["access_level"],
                )
            except ValidationError as exc:
                form.add_error(None, "; ".join(exc.messages))
            else:
                messages.success(request, "Acceso por almacén creado correctamente.")
                return redirect("warehouses:access", pk=self.warehouse.pk)
        return render(request, self.template_name, self._context(form))


class UserWarehouseAccessListView(WarehouseAccessManagementMixin, View):
    template_name = "warehouses/user_warehouse_access_list.html"

    def _load_user(self, user_pk: int) -> None:
        self.target_user = get_object_or_404(User, pk=user_pk, is_superuser=False)

    def _context(self, form=None) -> dict:
        return {
            "target_user": self.target_user,
            "accesses": self.target_user.warehouse_accesses.select_related(
                "warehouse", "created_by", "updated_by"
            ).order_by("warehouse__code", "pk"),
            "form": form or UserWarehouseAccessCreateForm(user=self.target_user),
            "access_levels": WarehouseUserAccess.AccessLevel.choices,
        }

    def get(self, request, user_pk: int) -> HttpResponse:
        self._load_user(user_pk)
        return render(request, self.template_name, self._context())

    def post(self, request, user_pk: int) -> HttpResponse:
        self._load_user(user_pk)
        form = UserWarehouseAccessCreateForm(request.POST, user=self.target_user)
        if form.is_valid():
            try:
                create_warehouse_user_access(
                    actor=request.user,
                    user_id=self.target_user.pk,
                    warehouse_id=form.cleaned_data["warehouse"].pk,
                    access_level=form.cleaned_data["access_level"],
                )
            except ValidationError as exc:
                form.add_error(None, "; ".join(exc.messages))
            else:
                messages.success(request, "Acceso por almacén creado correctamente.")
                return redirect("warehouses:user-access", user_pk=self.target_user.pk)
        return render(request, self.template_name, self._context(form))


class WarehouseAccessUpdateView(WarehouseAccessManagementMixin, View):
    def post(self, request, pk: int) -> HttpResponse:
        access = get_object_or_404(
            WarehouseUserAccess.objects.select_related("user", "warehouse"), pk=pk
        )
        form = WarehouseAccessUpdateForm(request.POST)
        return_to = request.POST.get("return_to", "warehouse")
        if not form.is_valid():
            messages.error(request, "Los datos del acceso no son válidos.")
            return self.redirect_for(access, return_to)
        try:
            updated = update_warehouse_user_access(
                actor=request.user,
                access_id=access.pk,
                access_level=form.cleaned_data["access_level"],
                expected_version=form.cleaned_data["expected_version"],
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return self.redirect_for(access, form.cleaned_data["return_to"])
        messages.success(request, "Nivel de acceso actualizado correctamente.")
        return self.redirect_for(updated, form.cleaned_data["return_to"])


class WarehouseAccessActiveView(WarehouseAccessManagementMixin, View):
    active = True

    def post(self, request, pk: int) -> HttpResponse:
        access = get_object_or_404(
            WarehouseUserAccess.objects.select_related("user", "warehouse"), pk=pk
        )
        form = WarehouseAccessActiveForm(request.POST)
        return_to = request.POST.get("return_to", "warehouse")
        if not form.is_valid():
            messages.error(request, "La versión del acceso no es válida.")
            return self.redirect_for(access, return_to)
        try:
            updated = set_warehouse_user_access_active(
                actor=request.user,
                access_id=access.pk,
                active=self.active,
                expected_version=form.cleaned_data["expected_version"],
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return self.redirect_for(access, form.cleaned_data["return_to"])
        action = "reactivado" if self.active else "desactivado"
        messages.success(request, f"Acceso {action} correctamente.")
        return self.redirect_for(updated, form.cleaned_data["return_to"])


class WarehouseAccessActivateView(WarehouseAccessActiveView):
    active = True


class WarehouseAccessDeactivateView(WarehouseAccessActiveView):
    active = False
