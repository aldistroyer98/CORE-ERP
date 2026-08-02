from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Prefetch, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.generic import DetailView, ListView

from apps.common.mixins import BusinessPermissionRequiredMixin
from apps.orders.models import CommercialRequest
from apps.warehouses.models import WarehouseUserAccess

from .forms import (
    CreateReservationForm,
    ExpectedReservationVersionForm,
    ReleaseReservationForm,
    ReservationOptionsForm,
)
from .models import ReservationLedgerEntry, StockReservation
from .policies import (
    visible_stock_reservation_allocations,
    visible_stock_reservations,
)
from .services import (
    ReservationShortageError,
    create_stock_reservation,
    preview_stock_reservation,
    release_stock_reservation,
    top_up_stock_reservation,
)


class StockReservationListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = (
        "reservations.view_all_stock_reservations",
        "reservations.view_own_stock_reservation",
    )
    model = StockReservation
    template_name = "reservations/reservation_list.html"
    context_object_name = "reservations"
    paginate_by = 25

    def has_permission(self) -> bool:
        return any(self.request.user.has_perm(item) for item in self.permission_required)

    def get_queryset(self):
        allocations = visible_stock_reservation_allocations(
            self.request.user
        ).with_consumed_quantity()
        queryset = (
            visible_stock_reservations(self.request.user)
            .select_related(
                "commercial_request__sales_advisor",
                "commercial_request__customer",
                "preferred_warehouse",
                "reserved_by",
            )
            .prefetch_related(
                Prefetch(
                    "lines__allocations",
                    queryset=allocations,
                )
            )
        )
        status = self.request.GET.get("status", "")
        if status:
            queryset = queryset.filter(status=status)
        query = self.request.GET.get("q", "").strip()
        if query:
            queryset = queryset.filter(
                Q(commercial_request__customer_legal_name_snapshot__icontains=query)
                | Q(commercial_request__customer__legal_name__icontains=query)
            )
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["statuses"] = StockReservation.Status.choices
        context["filters"] = self.request.GET
        params = self.request.GET.copy()
        params.pop("page", None)
        context["pagination_query"] = params.urlencode()
        return context


class PendingReservationListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "reservations.preview_stock_reservation"
    model = CommercialRequest
    template_name = "reservations/pending_list.html"
    context_object_name = "requests"
    paginate_by = 25

    def get_queryset(self):
        active_reservations = StockReservation.objects.filter(
            commercial_request_id=OuterRef("pk"), status__in=StockReservation.ACTIVE_STATUSES
        )
        partial_reservations = active_reservations.filter(
            status__in=(
                StockReservation.Status.PARTIALLY_RESERVED,
                StockReservation.Status.PARTIALLY_CONSUMED,
            )
        )
        return (
            CommercialRequest.objects.filter(status=CommercialRequest.Status.APPROVED)
            .annotate(
                has_active_reservation=Exists(active_reservations),
                has_partial_reservation=Exists(partial_reservations),
            )
            .filter(Q(has_active_reservation=False) | Q(has_partial_reservation=True))
            .select_related("customer", "sales_advisor")
            .prefetch_related("stock_reservations__lines__allocations")
            .distinct()
            .order_by("priority", "requested_delivery_date", "pk")
        )


class StockReservationDetailView(BusinessPermissionRequiredMixin, DetailView):
    permission_required = (
        "reservations.view_all_stock_reservations",
        "reservations.view_own_stock_reservation",
    )
    model = StockReservation
    template_name = "reservations/reservation_detail.html"
    context_object_name = "reservation"

    def has_permission(self) -> bool:
        return any(self.request.user.has_perm(item) for item in self.permission_required)

    def get_queryset(self):
        allocations = (
            visible_stock_reservation_allocations(self.request.user)
            .with_consumed_quantity()
            .select_related("warehouse", "location", "batch", "serial_number", "stock_balance")
        )
        ledger_entries = ReservationLedgerEntry.objects.filter(
            allocation_id__in=allocations.order_by().values("pk")
        ).select_related("actor")
        return (
            visible_stock_reservations(self.request.user)
            .select_related(
                "commercial_request__customer",
                "commercial_request__sales_advisor",
                "preferred_warehouse",
                "reserved_by",
                "released_by",
            )
            .prefetch_related(
                Prefetch("lines__allocations", queryset=allocations),
                Prefetch("ledger_entries", queryset=ledger_entries),
                "audit_events__actor",
            )
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["top_up_form"] = ExpectedReservationVersionForm(
            initial={"expected_version": self.object.version}
        )
        context["release_form"] = ReleaseReservationForm(
            initial={"expected_version": self.object.version}
        )
        return context


class ReservationPreviewView(BusinessPermissionRequiredMixin, View):
    permission_required = "reservations.preview_stock_reservation"

    def get(self, request, pk: int) -> HttpResponse:
        commercial_request = get_object_or_404(
            CommercialRequest, pk=pk, status=CommercialRequest.Status.APPROVED
        )
        form = ReservationOptionsForm(
            request.GET or None,
            actor=request.user,
            minimum_access_level=WarehouseUserAccess.AccessLevel.VIEW,
        )
        preview = None
        if form.is_bound and form.is_valid():
            preview = preview_stock_reservation(
                commercial_request=commercial_request,
                preferred_warehouse=form.cleaned_data["preferred_warehouse"],
                allow_cross_warehouse=form.cleaned_data["allow_cross_warehouse"],
                allow_partial=form.cleaned_data["allow_partial"],
                actor=request.user,
            )
        return render(
            request,
            "reservations/reservation_preview.html",
            {"commercial_request": commercial_request, "form": form, "preview": preview},
        )


class CreateReservationView(BusinessPermissionRequiredMixin, View):
    permission_required = "reservations.create_stock_reservation"

    def _request(self, pk):
        return get_object_or_404(CommercialRequest, pk=pk, status=CommercialRequest.Status.APPROVED)

    def get(self, request, pk: int) -> HttpResponse:
        commercial_request = self._request(pk)
        form = CreateReservationForm(
            actor=request.user,
            minimum_access_level=WarehouseUserAccess.AccessLevel.OPERATE,
            initial={
                "expected_request_version": commercial_request.version,
                "allow_cross_warehouse": True,
            },
        )
        return render(
            request,
            "reservations/reservation_form.html",
            {"commercial_request": commercial_request, "form": form},
        )

    def post(self, request, pk: int) -> HttpResponse:
        commercial_request = self._request(pk)
        form = CreateReservationForm(
            request.POST,
            actor=request.user,
            minimum_access_level=WarehouseUserAccess.AccessLevel.OPERATE,
        )
        if form.is_valid():
            try:
                result = create_stock_reservation(
                    commercial_request_id=pk,
                    actor=request.user,
                    expected_request_version=form.cleaned_data["expected_request_version"],
                    preferred_warehouse_id=(
                        form.cleaned_data["preferred_warehouse"].pk
                        if form.cleaned_data["preferred_warehouse"]
                        else None
                    ),
                    allow_cross_warehouse=form.cleaned_data["allow_cross_warehouse"],
                    allow_partial=form.cleaned_data["allow_partial"],
                    expires_at=form.cleaned_data["expires_at"],
                )
            except ReservationShortageError as exc:
                form.add_error(None, str(exc))
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Reserva registrada correctamente.")
                return redirect("reservations:detail", pk=result.reservation.pk)
        return render(
            request,
            "reservations/reservation_form.html",
            {"commercial_request": commercial_request, "form": form},
        )


class TopUpReservationView(BusinessPermissionRequiredMixin, View):
    permission_required = "reservations.top_up_stock_reservation"

    def get(self, request, pk: int) -> HttpResponse:
        raise Http404

    def post(self, request, pk: int) -> HttpResponse:
        form = ExpectedReservationVersionForm(request.POST)
        if form.is_valid():
            result = top_up_stock_reservation(
                reservation_id=pk,
                actor=request.user,
                expected_version=form.cleaned_data["expected_version"],
            )
            messages.success(request, "Reserva recalculada correctamente.")
            return redirect("reservations:detail", pk=result.reservation.pk)
        raise ValidationError(form.errors.as_text())


class ReleaseReservationView(BusinessPermissionRequiredMixin, View):
    permission_required = "reservations.release_stock_reservation"

    def get(self, request, pk: int) -> HttpResponse:
        raise Http404

    def post(self, request, pk: int) -> HttpResponse:
        form = ReleaseReservationForm(request.POST)
        if form.is_valid():
            result = release_stock_reservation(
                reservation_id=pk,
                actor=request.user,
                expected_version=form.cleaned_data["expected_version"],
                reason=form.cleaned_data["reason"],
            )
            messages.success(request, "Reserva liberada correctamente.")
            return redirect("reservations:detail", pk=result.reservation.pk)
        raise ValidationError(form.errors.as_text())
