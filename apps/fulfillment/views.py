from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Exists, OuterRef, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.generic import DetailView, ListView

from apps.common.mixins import BusinessPermissionRequiredMixin
from apps.orders.models import CommercialRequest
from apps.orders.policies import visible_commercial_requests
from apps.reservations.models import StockReservation, StockReservationAllocation
from apps.warehouses.policies import visible_warehouses

from .forms import (
    AddPackageItemForm,
    AssignmentForm,
    CreatePackageForm,
    DiscrepancyForm,
    ExpectedVersionForm,
    ReasonForm,
    RecordPickingForm,
    ReleaseToWarehouseForm,
    SealPackageForm,
    VerificationForm,
)
from .models import FulfillmentOrder, PackageItem, PickingList
from .policies import visible_fulfillment_orders, visible_packages, visible_picking_lists
from .services import (
    add_picking_line_to_package,
    assign_picking_list,
    cancel_fulfillment_before_dispatch,
    close_fulfillment_order,
    complete_packing,
    complete_picking,
    create_package,
    create_picking_wave_for_unassigned_allocations,
    record_picked_quantity,
    release_request_to_warehouse,
    remove_package_item,
    reopen_package,
    reopen_picking_after_discrepancy,
    report_picking_discrepancy,
    seal_package,
    start_picking,
    verify_picking,
)


def _error_message(exc: ValidationError) -> str:
    return "; ".join(exc.messages)


def _fulfillment_queryset(user):
    return (
        visible_fulfillment_orders(user)
        .select_related(
            "commercial_request__customer",
            "commercial_request__sales_advisor",
            "reservation",
            "released_by",
        )
        .prefetch_related(
            "picking_lists__warehouse",
            "picking_lists__assigned_to",
            "picking_lists__lines__product",
            "packages__origin_warehouse",
        )
    )


def _picking_queryset(user):
    return (
        visible_picking_lists(user)
        .select_related(
            "fulfillment_order__commercial_request__customer",
            "warehouse",
            "assigned_to",
        )
        .prefetch_related(
            "lines__product",
            "lines__location",
            "lines__batch",
            "lines__serial_number",
            "lines__picked_by",
            "lines__verified_by",
        )
    )


class FulfillmentOrderListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "fulfillment.view_fulfillment_orders"
    template_name = "fulfillment/fulfillment_list.html"
    context_object_name = "fulfillment_orders"
    paginate_by = 25

    def get_queryset(self):
        queryset = _fulfillment_queryset(self.request.user).annotate(
            picking_count=Count("picking_lists", distinct=True),
            package_count=Count("packages", distinct=True),
        )
        search = self.request.GET.get("q", "").strip()
        if search:
            numeric = search.upper().removeprefix("FUL-").lstrip("0") or "0"
            query = Q(commercial_request__customer__legal_name__icontains=search)
            if numeric.isdigit():
                query |= Q(pk=int(numeric))
            queryset = queryset.filter(query)
        status = self.request.GET.get("status", "")
        if status in FulfillmentOrder.Status.values:
            queryset = queryset.filter(status=status)
        return queryset.order_by("-created_at", "-pk")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        params = self.request.GET.copy()
        params.pop("page", None)
        context.update(
            {
                "statuses": FulfillmentOrder.Status.choices,
                "filters": self.request.GET,
                "pagination_query": params.urlencode(),
            }
        )
        return context


class PendingFulfillmentListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "fulfillment.release_to_warehouse"
    template_name = "fulfillment/pending_list.html"
    context_object_name = "commercial_requests"
    paginate_by = 25

    def get_queryset(self):
        warehouses = visible_warehouses(self.request.user, minimum_level="MANAGE")
        accessible_allocation = StockReservationAllocation.objects.filter(
            reservation_line__reservation__commercial_request_id=OuterRef("pk"),
            reservation_line__reservation__status__in=StockReservation.ACTIVE_STATUSES,
            status__in=StockReservationAllocation.ACTIVE_STATUSES,
            warehouse__in=warehouses,
        )
        active_fulfillment = FulfillmentOrder.objects.filter(
            commercial_request_id=OuterRef("pk")
        ).exclude(status__in=FulfillmentOrder.TERMINAL_STATUSES)
        return (
            visible_commercial_requests(self.request.user)
            .filter(status=CommercialRequest.Status.APPROVED)
            .annotate(
                has_accessible_allocation=Exists(accessible_allocation),
                has_active_fulfillment=Exists(active_fulfillment),
            )
            .filter(has_accessible_allocation=True, has_active_fulfillment=False)
            .select_related("customer", "sales_advisor")
            .order_by("requested_delivery_date", "-priority", "pk")
        )


class FulfillmentOrderDetailView(BusinessPermissionRequiredMixin, DetailView):
    permission_required = "fulfillment.view_fulfillment_orders"
    template_name = "fulfillment/fulfillment_detail.html"
    context_object_name = "fulfillment_order"

    def get_queryset(self):
        return _fulfillment_queryset(self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        fulfillment = self.object
        initial = {"expected_version": fulfillment.version}
        context.update(
            {
                "version_form": ExpectedVersionForm(initial=initial),
                "reason_form": ReasonForm(initial=initial),
                "package_form": CreatePackageForm(
                    initial=initial,
                    fulfillment_order=fulfillment,
                    actor=self.request.user,
                ),
            }
        )
        return context


class ReleaseRequestToWarehouseView(BusinessPermissionRequiredMixin, View):
    permission_required = "fulfillment.release_to_warehouse"
    template_name = "fulfillment/release_form.html"

    def _request(self, pk):
        return get_object_or_404(
            visible_commercial_requests(self.request.user).select_related("customer"),
            pk=pk,
            status=CommercialRequest.Status.APPROVED,
        )

    def get(self, request, pk: int) -> HttpResponse:
        commercial_request = self._request(pk)
        form = ReleaseToWarehouseForm(
            initial={"expected_request_version": commercial_request.version}
        )
        return render(
            request,
            self.template_name,
            {"commercial_request": commercial_request, "form": form},
        )

    def post(self, request, pk: int) -> HttpResponse:
        commercial_request = self._request(pk)
        form = ReleaseToWarehouseForm(request.POST)
        if form.is_valid():
            try:
                result = release_request_to_warehouse(
                    commercial_request_id=pk,
                    actor=request.user,
                    **form.cleaned_data,
                )
            except PermissionDenied:
                raise
            except ValidationError as exc:
                form.add_error(None, _error_message(exc))
            else:
                messages.success(
                    request,
                    "La solicitud ya estaba liberada."
                    if result.already_applied
                    else "Solicitud liberada a almacén correctamente.",
                )
                return redirect("fulfillment:detail", pk=result.fulfillment_order.pk)
        return render(
            request,
            self.template_name,
            {"commercial_request": commercial_request, "form": form},
            status=400,
        )


class CreatePickingWaveView(BusinessPermissionRequiredMixin, View):
    permission_required = "fulfillment.assign_picking"

    def post(self, request, pk: int) -> HttpResponse:
        fulfillment = get_object_or_404(visible_fulfillment_orders(request.user), pk=pk)
        try:
            result = create_picking_wave_for_unassigned_allocations(
                fulfillment_order=fulfillment,
                actor=request.user,
            )
        except PermissionDenied:
            raise
        except ValidationError as exc:
            messages.error(request, _error_message(exc))
        else:
            messages.success(
                request,
                "No había asignaciones nuevas."
                if result.already_applied
                else f"Se crearon {len(result.picking_lists)} listas nuevas.",
            )
        return redirect("fulfillment:detail", pk=pk)


class PickingListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "fulfillment.view_fulfillment_orders"
    template_name = "fulfillment/picking_list.html"
    context_object_name = "picking_lists"
    paginate_by = 25
    only_mine = False

    def get_queryset(self):
        queryset = _picking_queryset(self.request.user).annotate(line_count=Count("lines"))
        if self.only_mine:
            queryset = queryset.filter(assigned_to=self.request.user)
        status = self.request.GET.get("status", "")
        if status in PickingList.Status.values:
            queryset = queryset.filter(status=status)
        return queryset.order_by("warehouse__code", "status", "pk")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update({"statuses": PickingList.Status.choices, "filters": self.request.GET})
        return context


class MyPickingListView(PickingListView):
    only_mine = True


class PickingDetailView(BusinessPermissionRequiredMixin, DetailView):
    permission_required = "fulfillment.view_fulfillment_orders"
    template_name = "fulfillment/picking_detail.html"
    context_object_name = "picking_list"

    def get_queryset(self):
        return _picking_queryset(self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        picking_list = self.object
        initial = {"expected_version": picking_list.version}
        context.update(
            {
                "version_form": ExpectedVersionForm(initial=initial),
                "assignment_form": AssignmentForm(
                    initial=initial,
                    warehouse=picking_list.warehouse,
                ),
                "record_form": RecordPickingForm(
                    initial=initial,
                    picking_list=picking_list,
                ),
                "discrepancy_form": DiscrepancyForm(
                    initial=initial,
                    picking_list=picking_list,
                ),
                "verification_form": VerificationForm(initial=initial),
                "reason_form": ReasonForm(initial=initial),
            }
        )
        return context


class PickingActionView(BusinessPermissionRequiredMixin, View):
    service = None
    form_class = ExpectedVersionForm
    success_message = "Operación de picking completada."

    def get_picking(self, request, pk):
        return get_object_or_404(_picking_queryset(request.user), pk=pk)

    def get_form(self, request, picking_list):
        return self.form_class(request.POST)

    def service_kwargs(self, form):
        return {}

    def post(self, request, pk: int) -> HttpResponse:
        picking_list = self.get_picking(request, pk)
        form = self.get_form(request, picking_list)
        if not form.is_valid():
            messages.error(request, "Los datos de la operación no son válidos.")
            return redirect("fulfillment:picking-detail", pk=pk)
        try:
            result = self.service(
                picking_list_id=pk,
                actor=request.user,
                expected_version=form.cleaned_data["expected_version"],
                **self.service_kwargs(form),
            )
        except PermissionDenied:
            raise
        except ValidationError as exc:
            messages.error(request, _error_message(exc))
        else:
            messages.success(
                request,
                "La operación ya estaba aplicada."
                if result.already_applied
                else self.success_message,
            )
        return redirect("fulfillment:picking-detail", pk=pk)


class AssignPickingView(PickingActionView):
    permission_required = "fulfillment.assign_picking"
    service = staticmethod(assign_picking_list)
    form_class = AssignmentForm
    success_message = "Picking asignado correctamente."

    def get_form(self, request, picking_list):
        return self.form_class(request.POST, warehouse=picking_list.warehouse)

    def service_kwargs(self, form):
        return {"assigned_to": form.cleaned_data["assigned_to"]}


class StartPickingView(PickingActionView):
    permission_required = "fulfillment.perform_picking"
    service = staticmethod(start_picking)
    success_message = "Picking iniciado correctamente."


class CompletePickingView(PickingActionView):
    permission_required = "fulfillment.perform_picking"
    service = staticmethod(complete_picking)
    success_message = "Picking completado correctamente."


class VerifyPickingView(PickingActionView):
    permission_required = "fulfillment.verify_picking"
    service = staticmethod(verify_picking)
    form_class = VerificationForm
    success_message = "Picking verificado correctamente."

    def service_kwargs(self, form):
        return {"verification_notes": form.cleaned_data["verification_notes"]}


class ReopenPickingView(PickingActionView):
    permission_required = "fulfillment.resolve_picking_discrepancy"
    service = staticmethod(reopen_picking_after_discrepancy)
    form_class = ReasonForm
    success_message = "Picking reabierto correctamente."

    def service_kwargs(self, form):
        return {"reason": form.cleaned_data["reason"]}


class RecordPickingView(BusinessPermissionRequiredMixin, View):
    permission_required = "fulfillment.perform_picking"

    def post(self, request, pk: int) -> HttpResponse:
        picking_list = get_object_or_404(_picking_queryset(request.user), pk=pk)
        form = RecordPickingForm(request.POST, picking_list=picking_list)
        if form.is_valid():
            try:
                record_picked_quantity(
                    picking_line_id=form.cleaned_data["picking_line"].pk,
                    quantity=form.cleaned_data["quantity"],
                    actor=request.user,
                    expected_version=form.cleaned_data["expected_version"],
                )
            except PermissionDenied:
                raise
            except ValidationError as exc:
                messages.error(request, _error_message(exc))
            else:
                messages.success(request, "Cantidad recogida registrada.")
        else:
            messages.error(request, "Los datos de picking no son válidos.")
        return redirect("fulfillment:picking-detail", pk=pk)


class PickingDiscrepancyView(BusinessPermissionRequiredMixin, View):
    permission_required = "fulfillment.perform_picking"

    def post(self, request, pk: int) -> HttpResponse:
        picking_list = get_object_or_404(_picking_queryset(request.user), pk=pk)
        form = DiscrepancyForm(request.POST, picking_list=picking_list)
        if form.is_valid():
            try:
                report_picking_discrepancy(
                    picking_line_id=form.cleaned_data["picking_line"].pk,
                    discrepancy_type=form.cleaned_data["discrepancy_type"],
                    reason=form.cleaned_data["reason"],
                    actor=request.user,
                    expected_version=form.cleaned_data["expected_version"],
                )
            except PermissionDenied:
                raise
            except ValidationError as exc:
                messages.error(request, _error_message(exc))
            else:
                messages.success(request, "Discrepancia registrada.")
        else:
            messages.error(request, "La discrepancia no es válida.")
        return redirect("fulfillment:picking-detail", pk=pk)


class PackingDetailView(BusinessPermissionRequiredMixin, DetailView):
    permission_required = "fulfillment.view_fulfillment_orders"
    template_name = "fulfillment/packing_detail.html"
    context_object_name = "fulfillment_order"

    def get_queryset(self):
        return _fulfillment_queryset(self.request.user).prefetch_related(
            "picking_lists__lines__package_items",
            "packages__items__picking_line__product",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        fulfillment = self.object
        context["package_form"] = CreatePackageForm(
            initial={"expected_version": fulfillment.version},
            fulfillment_order=fulfillment,
            actor=self.request.user,
        )
        context["version_form"] = ExpectedVersionForm(
            initial={"expected_version": fulfillment.version}
        )
        return context


class PackageDetailView(BusinessPermissionRequiredMixin, DetailView):
    permission_required = "fulfillment.view_fulfillment_orders"
    template_name = "fulfillment/package_detail.html"
    context_object_name = "package"

    def get_queryset(self):
        return (
            visible_packages(self.request.user)
            .select_related("fulfillment_order", "origin_warehouse")
            .prefetch_related("items__picking_line__product")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        package = self.object
        initial = {"expected_version": package.version}
        context.update(
            {
                "item_form": AddPackageItemForm(initial=initial, package=package),
                "seal_form": SealPackageForm(initial=initial),
                "reason_form": ReasonForm(initial=initial),
            }
        )
        return context


class CreatePackageView(BusinessPermissionRequiredMixin, View):
    permission_required = "fulfillment.manage_packages"

    def post(self, request, pk: int) -> HttpResponse:
        fulfillment = get_object_or_404(visible_fulfillment_orders(request.user), pk=pk)
        form = CreatePackageForm(
            request.POST,
            fulfillment_order=fulfillment,
            actor=request.user,
        )
        if form.is_valid():
            data = form.cleaned_data.copy()
            warehouse = data.pop("origin_warehouse")
            try:
                result = create_package(
                    fulfillment_order_id=pk,
                    origin_warehouse_id=warehouse.pk,
                    actor=request.user,
                    **data,
                )
            except PermissionDenied:
                raise
            except ValidationError as exc:
                messages.error(request, _error_message(exc))
            else:
                messages.success(request, "Paquete creado correctamente.")
                return redirect("fulfillment:package-detail", pk=result.package.pk)
        else:
            messages.error(request, "Los datos del paquete no son válidos.")
        return redirect("fulfillment:packing", pk=pk)


class AddPackageItemView(BusinessPermissionRequiredMixin, View):
    permission_required = "fulfillment.manage_packages"

    def post(self, request, pk: int) -> HttpResponse:
        package = get_object_or_404(visible_packages(request.user), pk=pk)
        form = AddPackageItemForm(request.POST, package=package)
        if form.is_valid():
            try:
                add_picking_line_to_package(
                    package_id=pk,
                    picking_line_id=form.cleaned_data["picking_line"].pk,
                    quantity=form.cleaned_data["quantity"],
                    actor=request.user,
                    expected_version=form.cleaned_data["expected_version"],
                )
            except PermissionDenied:
                raise
            except ValidationError as exc:
                messages.error(request, _error_message(exc))
            else:
                messages.success(request, "Producto agregado al paquete.")
        else:
            messages.error(request, "El contenido indicado no es válido.")
        return redirect("fulfillment:package-detail", pk=pk)


class RemovePackageItemView(BusinessPermissionRequiredMixin, View):
    permission_required = "fulfillment.manage_packages"

    def post(self, request, pk: int, item_pk: int) -> HttpResponse:
        package = get_object_or_404(visible_packages(request.user), pk=pk)
        item = get_object_or_404(PackageItem, pk=item_pk, package=package)
        form = ExpectedVersionForm(request.POST)
        if form.is_valid():
            try:
                remove_package_item(
                    package_item_id=item.pk,
                    actor=request.user,
                    expected_version=form.cleaned_data["expected_version"],
                )
            except PermissionDenied:
                raise
            except ValidationError as exc:
                messages.error(request, _error_message(exc))
            else:
                messages.success(request, "Producto retirado del paquete.")
        return redirect("fulfillment:package-detail", pk=pk)


class PackageActionView(BusinessPermissionRequiredMixin, View):
    service = None
    form_class = ExpectedVersionForm
    success_message = "Paquete actualizado."

    def service_kwargs(self, form):
        return {}

    def post(self, request, pk: int) -> HttpResponse:
        package = get_object_or_404(visible_packages(request.user), pk=pk)
        form = self.form_class(request.POST)
        if form.is_valid():
            try:
                result = self.service(
                    package_id=package.pk,
                    actor=request.user,
                    expected_version=form.cleaned_data["expected_version"],
                    **self.service_kwargs(form),
                )
            except PermissionDenied:
                raise
            except ValidationError as exc:
                messages.error(request, _error_message(exc))
            else:
                messages.success(
                    request,
                    "La operación ya estaba aplicada."
                    if result.already_applied
                    else self.success_message,
                )
        else:
            messages.error(request, "Los datos de la operación no son válidos.")
        return redirect("fulfillment:package-detail", pk=pk)


class SealPackageView(PackageActionView):
    permission_required = "fulfillment.manage_packages"
    service = staticmethod(seal_package)
    form_class = SealPackageForm
    success_message = "Paquete sellado correctamente."

    def service_kwargs(self, form):
        return {"seal_number": form.cleaned_data["seal_number"]}


class ReopenPackageView(PackageActionView):
    permission_required = "fulfillment.manage_packages"
    service = staticmethod(reopen_package)
    form_class = ReasonForm
    success_message = "Paquete reabierto correctamente."

    def service_kwargs(self, form):
        return {"reason": form.cleaned_data["reason"]}


class CompletePackingView(BusinessPermissionRequiredMixin, View):
    permission_required = "fulfillment.manage_packages"

    def post(self, request, pk: int) -> HttpResponse:
        get_object_or_404(visible_fulfillment_orders(request.user), pk=pk)
        form = ExpectedVersionForm(request.POST)
        if form.is_valid():
            try:
                complete_packing(
                    fulfillment_order_id=pk,
                    actor=request.user,
                    expected_version=form.cleaned_data["expected_version"],
                )
            except PermissionDenied:
                raise
            except ValidationError as exc:
                messages.error(request, _error_message(exc))
            else:
                messages.success(request, "Packing completado correctamente.")
        return redirect("fulfillment:packing", pk=pk)


class CancelFulfillmentView(BusinessPermissionRequiredMixin, View):
    permission_required = "fulfillment.release_to_warehouse"

    def post(self, request, pk: int) -> HttpResponse:
        get_object_or_404(visible_fulfillment_orders(request.user), pk=pk)
        form = ReasonForm(request.POST)
        if form.is_valid():
            try:
                cancel_fulfillment_before_dispatch(
                    fulfillment_order_id=pk,
                    actor=request.user,
                    expected_version=form.cleaned_data["expected_version"],
                    reason=form.cleaned_data["reason"],
                )
            except PermissionDenied:
                raise
            except ValidationError as exc:
                messages.error(request, _error_message(exc))
            else:
                messages.success(request, "Fulfillment cancelado correctamente.")
        return redirect("fulfillment:detail", pk=pk)


class CloseFulfillmentView(BusinessPermissionRequiredMixin, View):
    permission_required = "shipping.close_fulfillment_order"

    def post(self, request, pk: int) -> HttpResponse:
        get_object_or_404(visible_fulfillment_orders(request.user), pk=pk)
        form = ExpectedVersionForm(request.POST)
        if form.is_valid():
            try:
                close_fulfillment_order(
                    fulfillment_order_id=pk,
                    actor=request.user,
                    expected_version=form.cleaned_data["expected_version"],
                )
            except PermissionDenied:
                raise
            except ValidationError as exc:
                messages.error(request, _error_message(exc))
            else:
                messages.success(request, "Fulfillment cerrado correctamente.")
        return redirect("fulfillment:detail", pk=pk)
