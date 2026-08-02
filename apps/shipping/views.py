from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views import View
from django.views.generic import DetailView, ListView

from apps.common.mixins import BusinessPermissionRequiredMixin
from apps.fulfillment.policies import visible_fulfillment_orders
from apps.warehouses.policies import visible_warehouses

from .forms import (
    DeliveryConfirmationForm,
    DeliveryEvidenceForm,
    ExpectedShipmentVersionForm,
    PrepareShipmentForm,
    ShipmentForm,
)
from .models import Shipment
from .policies import visible_shipments
from .services import (
    add_delivery_evidence,
    confirm_shipment_delivery,
    create_shipment,
    dispatch_shipment,
    prepare_shipment_from_packages,
)


class ShipmentListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "shipping.view_shipment"
    model = Shipment
    template_name = "shipping/shipment_list.html"
    context_object_name = "shipments"
    paginate_by = 25

    def get_queryset(self):
        queryset = visible_shipments(self.request.user)
        status = self.request.GET.get("status", "")
        if status in Shipment.Status.values:
            queryset = queryset.filter(status=status)
        warehouse = self.request.GET.get("warehouse", "").strip()
        if warehouse:
            queryset = queryset.filter(origin_warehouse__code__icontains=warehouse)
        return queryset


class ShipmentDetailView(BusinessPermissionRequiredMixin, DetailView):
    permission_required = "shipping.view_shipment"
    template_name = "shipping/shipment_detail.html"
    context_object_name = "shipment"

    def get_queryset(self):
        return visible_shipments(self.request.user).prefetch_related(
            "shipment_packages__package",
            "lines__product",
            "lines__batch",
            "lines__serial_number",
            "delivery_evidence",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        shipment = self.object
        context.update(
            prepare_form=PrepareShipmentForm(
                shipment=shipment, initial={"expected_version": shipment.version}
            ),
            dispatch_form=ExpectedShipmentVersionForm(
                initial={"expected_version": shipment.version}
            ),
            delivery_form=DeliveryConfirmationForm(initial={"expected_version": shipment.version}),
            evidence_form=DeliveryEvidenceForm(),
        )
        return context


class ShipmentCreateView(BusinessPermissionRequiredMixin, View):
    permission_required = "shipping.create_shipment"

    def get_fulfillment(self):
        return get_object_or_404(
            visible_fulfillment_orders(self.request.user), pk=self.kwargs["fulfillment_id"]
        )

    def get(self, request, *args, **kwargs):
        self.fulfillment = self.get_fulfillment()
        form = ShipmentForm(warehouse_queryset=visible_warehouses(request.user))
        return render(
            request,
            "shipping/shipment_form.html",
            {"form": form, "fulfillment": self.fulfillment},
        )

    def post(self, request, *args, **kwargs):
        self.fulfillment = self.get_fulfillment()
        form = ShipmentForm(request.POST, warehouse_queryset=visible_warehouses(request.user))
        if form.is_valid():
            try:
                cleaned = form.cleaned_data.copy()
                origin_warehouse = cleaned.pop("origin_warehouse")
                shipment_type = cleaned.pop("shipment_type")
                shipment = create_shipment(
                    fulfillment_order_id=self.fulfillment.pk,
                    actor=request.user,
                    origin_warehouse=origin_warehouse,
                    shipment_type=shipment_type,
                    **cleaned,
                )
            except (ValidationError, PermissionDenied) as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Shipment creado en borrador.")
                return HttpResponseRedirect(reverse("shipping:detail", args=(shipment.pk,)))
        return render(
            request,
            "shipping/shipment_form.html",
            {"form": form, "fulfillment": self.fulfillment},
            status=400,
        )


class ShipmentActionView(BusinessPermissionRequiredMixin, View):
    def get_shipment(self):
        return get_object_or_404(visible_shipments(self.request.user), pk=self.kwargs["pk"])


class PrepareShipmentView(ShipmentActionView):
    permission_required = "shipping.prepare_shipment"

    def post(self, request, *args, **kwargs):
        shipment = self.get_shipment()
        form = PrepareShipmentForm(request.POST, shipment=shipment)
        if form.is_valid():
            try:
                result = prepare_shipment_from_packages(
                    shipment_id=shipment.pk,
                    package_ids=form.cleaned_data["packages"].values_list("pk", flat=True),
                    actor=request.user,
                    expected_version=form.cleaned_data["expected_version"],
                )
                messages.success(
                    request,
                    "El Shipment ya estaba preparado."
                    if result.already_applied
                    else "Shipment preparado y congelado.",
                )
            except (ValidationError, PermissionDenied) as exc:
                messages.error(request, "; ".join(exc.messages))
        else:
            messages.error(request, "Revise los paquetes y la versión del Shipment.")
        return HttpResponseRedirect(reverse("shipping:detail", args=(shipment.pk,)))


class DispatchShipmentView(ShipmentActionView):
    permission_required = "shipping.dispatch_shipment"

    def post(self, request, *args, **kwargs):
        shipment = self.get_shipment()
        form = ExpectedShipmentVersionForm(request.POST)
        if form.is_valid():
            try:
                result = dispatch_shipment(
                    shipment_id=shipment.pk,
                    actor=request.user,
                    expected_version=form.cleaned_data["expected_version"],
                )
                messages.success(
                    request,
                    "El Shipment ya estaba despachado."
                    if result.already_dispatched
                    else "Despacho confirmado de forma atómica.",
                )
            except (ValidationError, PermissionDenied) as exc:
                messages.error(request, "; ".join(exc.messages))
        else:
            messages.error(request, "La versión enviada no es válida.")
        return HttpResponseRedirect(reverse("shipping:detail", args=(shipment.pk,)))


class DeliverShipmentView(ShipmentActionView):
    permission_required = "shipping.confirm_delivery"

    def post(self, request, *args, **kwargs):
        shipment = self.get_shipment()
        form = DeliveryConfirmationForm(request.POST)
        if form.is_valid():
            try:
                result = confirm_shipment_delivery(
                    shipment_id=shipment.pk, actor=request.user, **form.cleaned_data
                )
                messages.success(
                    request,
                    "La entrega ya estaba confirmada."
                    if result.already_applied
                    else "Entrega confirmada.",
                )
            except (ValidationError, PermissionDenied) as exc:
                messages.error(request, "; ".join(exc.messages))
        else:
            messages.error(request, "Revise los datos de entrega.")
        return HttpResponseRedirect(reverse("shipping:detail", args=(shipment.pk,)))


class DeliveryEvidenceView(ShipmentActionView):
    permission_required = "shipping.upload_delivery_evidence"

    def post(self, request, *args, **kwargs):
        shipment = self.get_shipment()
        form = DeliveryEvidenceForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                add_delivery_evidence(
                    shipment_id=shipment.pk, actor=request.user, **form.cleaned_data
                )
                messages.success(request, "Evidencia de entrega registrada.")
            except (ValidationError, PermissionDenied) as exc:
                messages.error(request, "; ".join(exc.messages))
        else:
            messages.error(request, "La evidencia no cumple las validaciones de seguridad.")
        return HttpResponseRedirect(reverse("shipping:detail", args=(shipment.pk,)))
