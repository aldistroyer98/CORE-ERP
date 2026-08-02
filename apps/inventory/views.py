from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.views import View
from django.views.generic import DetailView, ListView, TemplateView

from apps.catalog.models import Product
from apps.common.mixins import BusinessPermissionRequiredMixin
from apps.traceability.models import Batch, QualityStatus, SerialNumber
from apps.warehouses.models import WarehouseLocation
from apps.warehouses.policies import visible_warehouses

from .forms import ReverseMovementForm, StockMovementForm, StockMovementLineFormSetFactory
from .models import StockBalance, StockLedgerEntry, StockMovement
from .services import post_stock_movement, reverse_stock_movement, save_stock_movement_draft


def _visible_movements(user):
    warehouse_scope = visible_warehouses(user)
    return StockMovement.objects.filter(
        Q(lines__source_warehouse__in=warehouse_scope)
        | Q(lines__destination_warehouse__in=warehouse_scope)
        | Q(lines__isnull=True, status=StockMovement.Status.DRAFT, created_by=user)
    ).distinct()


class InventoryDashboardView(BusinessPermissionRequiredMixin, TemplateView):
    permission_required = "inventory.view_stock"
    template_name = "inventory/dashboard.html"

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        warehouse_scope = visible_warehouses(self.request.user)
        movements = _visible_movements(self.request.user)
        context.update(
            {
                "positive_balance_count": StockBalance.objects.with_stock()
                .filter(warehouse__in=warehouse_scope)
                .count(),
                "draft_count": movements.filter(status=StockMovement.Status.DRAFT).count(),
                "posted_count": movements.filter(status=StockMovement.Status.POSTED).count(),
            }
        )
        return context


class StockListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "inventory.view_stock"
    model = StockBalance
    template_name = "inventory/stock_list.html"
    context_object_name = "balances"
    paginate_by = 25

    def get_queryset(self):
        queryset = (
            StockBalance.objects.with_available()
            .select_related("product", "warehouse", "location", "batch", "serial_number")
            .filter(warehouse__in=visible_warehouses(self.request.user))
        )
        search = self.request.GET.get("q", "").strip()
        if search:
            queryset = queryset.filter(
                Q(product__code__icontains=search)
                | Q(product__name__icontains=search)
                | Q(batch__code__icontains=search)
                | Q(serial_number__serial_number__icontains=search)
            )
        for parameter, field in (
            ("warehouse", "warehouse_id"),
            ("location", "location_id"),
            ("batch", "batch_id"),
            ("serial", "serial_number_id"),
        ):
            value = self.request.GET.get(parameter, "")
            if value.isdigit():
                queryset = queryset.filter(**{field: value})
        quality_status = self.request.GET.get("quality_status", "")
        if quality_status in QualityStatus.values:
            queryset = queryset.filter(quality_status=quality_status)
        if self.request.GET.get("positive") == "true":
            queryset = queryset.with_stock()
        ordering = self.request.GET.get("order", "product")
        ordering_map = {
            "product": ("product__code", "warehouse__code", "location__code"),
            "warehouse": ("warehouse__code", "location__code", "product__code"),
            "expiry": (
                "batch__expiry_date",
                "batch__code",
                "product__code",
                "warehouse__code",
            ),
            "quantity": ("-physical_quantity", "product__code"),
        }
        return queryset.order_by(*ordering_map.get(ordering, ordering_map["product"]))

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        params = self.request.GET.copy()
        params.pop("page", None)
        context.update(
            {
                "warehouses": visible_warehouses(self.request.user)
                .filter(is_active=True)
                .order_by("code"),
                "locations": WarehouseLocation.objects.filter(
                    is_active=True, warehouse__in=visible_warehouses(self.request.user)
                ).order_by("warehouse__code", "code"),
                "batches": Batch.objects.active().select_related("product").fefo_ordered(),
                "serials": SerialNumber.objects.active()
                .select_related("product")
                .order_by("product__code", "serial_number"),
                "quality_statuses": QualityStatus.choices,
                "filters": self.request.GET,
                "pagination_query": params.urlencode(),
            }
        )
        return context


class MovementListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "inventory.view_stock"
    model = StockMovement
    template_name = "inventory/movement_list.html"
    context_object_name = "movements"
    paginate_by = 25

    def get_queryset(self):
        queryset = (
            _visible_movements(self.request.user)
            .select_related("created_by", "posted_by")
            .annotate(line_count=Count("lines"))
        )
        search = self.request.GET.get("q", "").strip()
        if search:
            numeric = search.upper().removeprefix("MOV-").lstrip("0") or "0"
            query = Q(reference_number__icontains=search) | Q(external_reference__icontains=search)
            if numeric.isdigit():
                query |= Q(pk=int(numeric))
            queryset = queryset.filter(query)
        for parameter in ("movement_type", "status"):
            value = self.request.GET.get(parameter, "")
            if value:
                queryset = queryset.filter(**{parameter: value})
        date_from = parse_date(self.request.GET.get("date_from", ""))
        date_to = parse_date(self.request.GET.get("date_to", ""))
        if date_from:
            queryset = queryset.filter(created_at__date__gte=date_from)
        if date_to:
            queryset = queryset.filter(created_at__date__lte=date_to)
        return queryset.order_by("-created_at", "-pk")

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        params = self.request.GET.copy()
        params.pop("page", None)
        context.update(
            {
                "movement_types": StockMovement.MovementType.choices,
                "statuses": StockMovement.Status.choices,
                "filters": self.request.GET,
                "pagination_query": params.urlencode(),
            }
        )
        return context


class MovementFormView(BusinessPermissionRequiredMixin, View):
    permission_required = "inventory.create_stock_movement"
    template_name = "inventory/movement_form.html"
    movement = None

    def get_movement(self):
        return None

    def _forms(self, data=None):
        movement = self.movement or StockMovement()
        form = StockMovementForm(data, instance=movement, actor=self.request.user)
        formset = StockMovementLineFormSetFactory(
            data,
            instance=movement,
            prefix="lines",
            form_kwargs={"actor": self.request.user},
        )
        return form, formset

    def get(self, request, *args, **kwargs) -> HttpResponse:
        self.movement = self.get_movement()
        form, formset = self._forms()
        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "movement": self.movement},
        )

    def post(self, request, *args, **kwargs) -> HttpResponse:
        self.movement = self.get_movement()
        form, formset = self._forms(request.POST)
        if form.is_valid() and formset.is_valid():
            try:
                movement = save_stock_movement_draft(form=form, formset=formset, actor=request.user)
            except PermissionDenied:
                raise
            except (ValidationError, IntegrityError) as exc:
                message = (
                    "; ".join(exc.messages)
                    if isinstance(exc, ValidationError)
                    else "El movimiento entra en conflicto con información existente."
                )
                form.add_error(None, message)
            else:
                messages.success(request, "Borrador guardado correctamente.")
                return redirect("inventory:movement-detail", pk=movement.pk)
        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "movement": self.movement},
            status=400,
        )


class MovementCreateView(MovementFormView):
    pass


class MovementUpdateView(MovementFormView):
    def get_movement(self):
        movement = get_object_or_404(_visible_movements(self.request.user), pk=self.kwargs["pk"])
        if movement.status != StockMovement.Status.DRAFT:
            raise PermissionDenied("Los movimientos publicados no pueden editarse.")
        return movement


class MovementDetailView(BusinessPermissionRequiredMixin, DetailView):
    permission_required = "inventory.view_stock"
    model = StockMovement
    template_name = "inventory/movement_detail.html"
    context_object_name = "movement"

    def get_queryset(self):
        return (
            _visible_movements(self.request.user)
            .select_related(
                "created_by",
                "updated_by",
                "posted_by",
                "reversed_by",
                "reverses",
                "reversal",
            )
            .prefetch_related(
                "lines__product",
                "lines__batch",
                "lines__serial_number",
                "lines__source_warehouse",
                "lines__source_location",
                "lines__destination_warehouse",
                "lines__destination_location",
                "ledger_entries__warehouse",
                "ledger_entries__location",
                "ledger_entries__batch",
                "ledger_entries__serial_number",
                "audit_events__actor",
            )
        )

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context["reverse_form"] = ReverseMovementForm()
        return context


class MovementPostView(BusinessPermissionRequiredMixin, View):
    permission_required = "inventory.post_stock_movement"

    def post(self, request, pk: int) -> HttpResponse:
        movement = get_object_or_404(_visible_movements(request.user), pk=pk)
        try:
            result = post_stock_movement(movement, request.user)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.info(
                request,
                "Este movimiento ya fue publicado."
                if result.already_posted
                else "Movimiento publicado correctamente.",
            )
        return redirect("inventory:movement-detail", pk=pk)


class MovementReverseView(BusinessPermissionRequiredMixin, View):
    permission_required = "inventory.reverse_stock_movement"

    def post(self, request, pk: int) -> HttpResponse:
        movement = get_object_or_404(_visible_movements(request.user), pk=pk)
        form = ReverseMovementForm(request.POST)
        if not form.is_valid():
            messages.error(request, "La reversión requiere un motivo válido.")
            return redirect("inventory:movement-detail", pk=pk)
        try:
            reversal = reverse_stock_movement(movement, request.user, form.cleaned_data["reason"])
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("inventory:movement-detail", pk=pk)
        messages.success(request, "Movimiento revertido correctamente.")
        return redirect("inventory:movement-detail", pk=reversal.pk)


class LedgerListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "inventory.view_stock_ledger"
    model = StockLedgerEntry
    template_name = "inventory/ledger_list.html"
    context_object_name = "entries"
    paginate_by = 30

    def get_queryset(self):
        queryset = StockLedgerEntry.objects.select_related(
            "movement",
            "product",
            "warehouse",
            "location",
            "batch",
            "serial_number",
            "actor",
        ).filter(warehouse__in=visible_warehouses(self.request.user))
        for parameter, field in (
            ("product", "product_id"),
            ("warehouse", "warehouse_id"),
            ("location", "location_id"),
            ("batch", "batch_id"),
            ("serial", "serial_number_id"),
        ):
            value = self.request.GET.get(parameter, "")
            if value.isdigit():
                queryset = queryset.filter(**{field: value})
        quality_status = self.request.GET.get("quality_status", "")
        if quality_status in QualityStatus.values:
            queryset = queryset.filter(quality_status=quality_status)
        date_from = parse_date(self.request.GET.get("date_from", ""))
        date_to = parse_date(self.request.GET.get("date_to", ""))
        if date_from:
            queryset = queryset.filter(effective_at__date__gte=date_from)
        if date_to:
            queryset = queryset.filter(effective_at__date__lte=date_to)
        return queryset.order_by("-effective_at", "-pk")

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        params = self.request.GET.copy()
        params.pop("page", None)
        context.update(
            {
                "products": Product.objects.filter(is_active=True).order_by("code"),
                "warehouses": visible_warehouses(self.request.user)
                .filter(is_active=True)
                .order_by("code"),
                "locations": WarehouseLocation.objects.filter(
                    is_active=True, warehouse__in=visible_warehouses(self.request.user)
                ).order_by("warehouse__code", "code"),
                "batches": Batch.objects.select_related("product").order_by(
                    "product__code", "code"
                ),
                "serials": SerialNumber.objects.select_related("product").order_by(
                    "product__code", "serial_number"
                ),
                "quality_statuses": QualityStatus.choices,
                "filters": self.request.GET,
                "pagination_query": params.urlencode(),
            }
        )
        return context
