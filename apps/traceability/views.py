from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import DecimalField, Exists, OuterRef, Prefetch, Q, Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, ListView, TemplateView

from apps.audit.models import TraceabilityAuditEvent
from apps.audit.services import record_traceability_event
from apps.common.mixins import BusinessPermissionRequiredMixin
from apps.inventory.models import StockBalance
from apps.warehouses.models import WarehouseUserAccess
from apps.warehouses.policies import visible_warehouses

from .forms import (
    BatchForm,
    FefoSuggestionForm,
    QualityInspectionForm,
    ReverseQualityInspectionForm,
    SerialNumberForm,
)
from .models import Batch, QualityInspection, QualityStatus, SerialNumber
from .services import (
    post_quality_inspection,
    reverse_quality_inspection,
    save_quality_inspection_draft,
    save_traceable_identity,
    set_traceable_identity_active,
    suggest_fefo_allocation,
)

DECIMAL_OUTPUT = DecimalField(max_digits=20, decimal_places=6)


def _visible_stock_balances(user):
    return StockBalance.objects.filter(
        warehouse__in=visible_warehouses(
            user,
            minimum_level=WarehouseUserAccess.AccessLevel.VIEW,
        )
    ).select_related("warehouse", "location")


class TraceabilityDashboardView(BusinessPermissionRequiredMixin, TemplateView):
    permission_required = "traceability.view_batch_traceability"
    template_name = "traceability/dashboard.html"

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        visible_balances = _visible_stock_balances(self.request.user)
        visible_warehouse_ids = visible_warehouses(
            self.request.user,
            minimum_level=WarehouseUserAccess.AccessLevel.VIEW,
        ).values("pk")
        context.update(
            {
                "active_batches": Batch.objects.active().count(),
                "expired_batches": Batch.objects.active().expired().count(),
                "serials_with_stock": SerialNumber.objects.filter(
                    stock_balances__in=visible_balances,
                    stock_balances__physical_quantity__gt=0,
                )
                .distinct()
                .count(),
                "draft_inspections": QualityInspection.objects.filter(
                    status=QualityInspection.Status.DRAFT,
                    warehouse_id__in=visible_warehouse_ids,
                ).count(),
            }
        )
        return context


class BatchListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "traceability.view_batch_traceability"
    model = Batch
    template_name = "traceability/batch_list.html"
    context_object_name = "batches"
    paginate_by = 25

    def get_queryset(self):
        visible_warehouse_ids = visible_warehouses(
            self.request.user,
            minimum_level=WarehouseUserAccess.AccessLevel.VIEW,
        ).values("pk")
        queryset = Batch.objects.select_related("product__brand", "product__category").annotate(
            physical_total=Coalesce(
                Sum(
                    "stock_balances__physical_quantity",
                    filter=Q(stock_balances__warehouse_id__in=visible_warehouse_ids),
                ),
                0,
                output_field=DECIMAL_OUTPUT,
            ),
            allocatable_total=Coalesce(
                Sum(
                    "stock_balances__physical_quantity",
                    filter=Q(
                        stock_balances__quality_status=QualityStatus.RELEASED,
                        stock_balances__blocked_quantity=0,
                        stock_balances__reserved_quantity=0,
                        stock_balances__warehouse_id__in=visible_warehouse_ids,
                        expiry_date__gte=timezone.localdate(),
                        is_active=True,
                    ),
                ),
                0,
                output_field=DECIMAL_OUTPUT,
            ),
        )
        search = self.request.GET.get("q", "").strip()
        if search:
            queryset = queryset.filter(
                Q(code__icontains=search)
                | Q(product__code__icontains=search)
                | Q(product__name__icontains=search)
            )
        mappings = {
            "product": "product_id",
            "brand": "product__brand_id",
            "category": "product__category_id",
        }
        for parameter, field in mappings.items():
            value = self.request.GET.get(parameter, "")
            if value.isdigit():
                queryset = queryset.filter(**{field: value})
        active = self.request.GET.get("active", "")
        if active in {"true", "false"}:
            queryset = queryset.filter(is_active=active == "true")
        expiry = self.request.GET.get("expiry", "")
        today = timezone.localdate()
        if expiry == "expired":
            queryset = queryset.filter(expiry_date__lt=today)
        elif expiry == "soon":
            queryset = queryset.filter(
                expiry_date__gte=today, expiry_date__lte=today + timedelta(days=90)
            )
        date_from = self.request.GET.get("expiry_from", "")
        date_to = self.request.GET.get("expiry_to", "")
        if date_from:
            queryset = queryset.filter(expiry_date__gte=date_from)
        if date_to:
            queryset = queryset.filter(expiry_date__lte=date_to)
        if not self.request.user.has_perm(
            "traceability.manage_batches"
        ) and not self.request.user.has_perm("traceability.view_traceability_audit"):
            queryset = queryset.annotate(
                _has_released_stock=Exists(
                    StockBalance.objects.filter(
                        batch_id=OuterRef("pk"),
                        warehouse_id__in=visible_warehouse_ids,
                        quality_status=QualityStatus.RELEASED,
                        physical_quantity__gt=0,
                    )
                )
            ).filter(_has_released_stock=True)
        return queryset.order_by("product__code", "code")

    def get_context_data(self, **kwargs) -> dict:
        from apps.catalog.models import Brand, Product, ProductCategory

        context = super().get_context_data(**kwargs)
        params = self.request.GET.copy()
        params.pop("page", None)
        context.update(
            {
                "products": Product.objects.filter(tracking_mode=Product.TrackingMode.BATCH),
                "brands": Brand.objects.all(),
                "categories": ProductCategory.objects.all(),
                "filters": self.request.GET,
                "pagination_query": params.urlencode(),
                "today": timezone.localdate(),
            }
        )
        return context


class IdentityFormView(BusinessPermissionRequiredMixin, View):
    model = None
    form_class = None
    permission_required = ""
    template_name = "traceability/identity_form.html"
    detail_url_name = ""
    object = None

    def get_object(self):
        return None

    def get(self, request, *args, **kwargs) -> HttpResponse:
        self.object = self.get_object()
        form = self.form_class(instance=self.object)
        return render(request, self.template_name, {"form": form, "object": self.object})

    def post(self, request, *args, **kwargs) -> HttpResponse:
        self.object = self.get_object()
        form = self.form_class(request.POST, instance=self.object)
        if form.is_valid():
            try:
                instance = save_traceable_identity(form=form, actor=request.user)
            except (ValidationError, PermissionDenied) as exc:
                if isinstance(exc, PermissionDenied):
                    raise
                form.add_error(None, "; ".join(exc.messages))
            else:
                messages.success(request, "Registro guardado correctamente.")
                return redirect(self.detail_url_name, pk=instance.pk)
        return render(
            request,
            self.template_name,
            {"form": form, "object": self.object},
            status=400,
        )


class BatchCreateView(IdentityFormView):
    permission_required = "traceability.manage_batches"
    model = Batch
    form_class = BatchForm
    detail_url_name = "traceability:batch-detail"


class BatchUpdateView(BatchCreateView):
    def get_object(self):
        return get_object_or_404(Batch, pk=self.kwargs["pk"])


class BatchDetailView(BusinessPermissionRequiredMixin, DetailView):
    permission_required = "traceability.view_batch_traceability"
    model = Batch
    template_name = "traceability/batch_detail.html"
    context_object_name = "batch"

    def get_queryset(self):
        visible_balances = _visible_stock_balances(self.request.user)
        return Batch.objects.select_related("product", "created_by", "updated_by").prefetch_related(
            Prefetch("stock_balances", queryset=visible_balances),
            "stock_ledger_entries__movement",
            "quality_inspections",
            "traceability_audit_events__actor",
        )


class BatchHistoryView(BatchDetailView):
    template_name = "traceability/batch_history.html"


class IdentityActiveView(BusinessPermissionRequiredMixin, View):
    model = None
    permission_required = ""
    active = True
    detail_url_name = ""

    def post(self, request, pk: int) -> HttpResponse:
        try:
            instance = set_traceable_identity_active(
                model=self.model, pk=pk, active=self.active, actor=request.user
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.success(request, "Estado actualizado correctamente.")
        return redirect(self.detail_url_name, pk=instance.pk if "instance" in locals() else pk)


class BatchActivateView(IdentityActiveView):
    permission_required = "traceability.manage_batches"
    model = Batch
    active = True
    detail_url_name = "traceability:batch-detail"


class BatchDeactivateView(BatchActivateView):
    active = False


class SerialListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "traceability.view_serial_traceability"
    model = SerialNumber
    template_name = "traceability/serial_list.html"
    context_object_name = "serials"
    paginate_by = 25

    def get_queryset(self):
        visible_balances = _visible_stock_balances(self.request.user)
        queryset = SerialNumber.objects.select_related("product").prefetch_related(
            Prefetch("stock_balances", queryset=visible_balances)
        )
        search = self.request.GET.get("q", "").strip()
        if search:
            queryset = queryset.filter(
                Q(serial_number__icontains=search)
                | Q(manufacturer_serial__icontains=search)
                | Q(product__code__icontains=search)
            )
        active = self.request.GET.get("active", "")
        if active in {"true", "false"}:
            queryset = queryset.filter(is_active=active == "true")
        stock = self.request.GET.get("stock", "")
        if stock == "true":
            queryset = queryset.filter(
                stock_balances__in=visible_balances,
                stock_balances__physical_quantity__gt=0,
            )
        elif stock == "false":
            queryset = queryset.exclude(
                stock_balances__in=visible_balances,
                stock_balances__physical_quantity__gt=0,
            )
        return queryset.distinct().order_by("product__code", "serial_number")

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        params = self.request.GET.copy()
        params.pop("page", None)
        context["filters"] = self.request.GET
        context["pagination_query"] = params.urlencode()
        return context


class SerialCreateView(IdentityFormView):
    permission_required = "traceability.manage_serial_numbers"
    model = SerialNumber
    form_class = SerialNumberForm
    detail_url_name = "traceability:serial-detail"


class SerialUpdateView(SerialCreateView):
    def get_object(self):
        return get_object_or_404(SerialNumber, pk=self.kwargs["pk"])


class SerialDetailView(BusinessPermissionRequiredMixin, DetailView):
    permission_required = "traceability.view_serial_traceability"
    model = SerialNumber
    template_name = "traceability/serial_detail.html"
    context_object_name = "serial"

    def get_queryset(self):
        visible_balances = _visible_stock_balances(self.request.user)
        return SerialNumber.objects.select_related(
            "product", "created_by", "updated_by"
        ).prefetch_related(
            Prefetch("stock_balances", queryset=visible_balances),
            "stock_ledger_entries__movement",
            "quality_inspections",
            "traceability_audit_events__actor",
        )


class SerialHistoryView(SerialDetailView):
    template_name = "traceability/serial_history.html"


class SerialActivateView(IdentityActiveView):
    permission_required = "traceability.manage_serial_numbers"
    model = SerialNumber
    active = True
    detail_url_name = "traceability:serial-detail"


class SerialDeactivateView(SerialActivateView):
    active = False


class QualityInspectionListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "traceability.view_qualityinspection"
    model = QualityInspection
    template_name = "traceability/inspection_list.html"
    context_object_name = "inspections"
    paginate_by = 25

    def get_queryset(self):
        visible_warehouse_ids = visible_warehouses(
            self.request.user,
            minimum_level=WarehouseUserAccess.AccessLevel.VIEW,
        ).values("pk")
        queryset = QualityInspection.objects.select_related(
            "batch__product", "serial_number__product", "warehouse", "location", "inspected_by"
        ).filter(warehouse_id__in=visible_warehouse_ids)
        for parameter in ("status", "decision", "source_quality_status"):
            value = self.request.GET.get(parameter, "")
            if value:
                queryset = queryset.filter(**{parameter: value})
        search = self.request.GET.get("q", "").strip()
        if search:
            number = search.upper().removeprefix("QI-").lstrip("0") or "0"
            query = Q(batch__code__icontains=search) | Q(
                serial_number__serial_number__icontains=search
            )
            if number.isdigit():
                query |= Q(pk=int(number))
            queryset = queryset.filter(query)
        return queryset.order_by("-created_at", "-pk")

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        params = self.request.GET.copy()
        params.pop("page", None)
        context.update(
            {
                "statuses": QualityInspection.Status.choices,
                "decisions": QualityInspection.Decision.choices,
                "quality_statuses": QualityStatus.choices,
                "filters": self.request.GET,
                "pagination_query": params.urlencode(),
            }
        )
        return context


class QualityInspectionFormView(BusinessPermissionRequiredMixin, View):
    permission_required = "traceability.create_quality_inspection"
    template_name = "traceability/inspection_form.html"
    inspection = None

    def get_object(self):
        return None

    def get(self, request, *args, **kwargs) -> HttpResponse:
        self.inspection = self.get_object()
        return render(
            request,
            self.template_name,
            {
                "form": QualityInspectionForm(instance=self.inspection, actor=request.user),
                "inspection": self.inspection,
            },
        )

    def post(self, request, *args, **kwargs) -> HttpResponse:
        self.inspection = self.get_object()
        form = QualityInspectionForm(request.POST, instance=self.inspection, actor=request.user)
        if form.is_valid():
            try:
                inspection = save_quality_inspection_draft(form=form, actor=request.user)
            except ValidationError as exc:
                form.add_error(None, "; ".join(exc.messages))
            else:
                messages.success(request, "Inspección guardada correctamente.")
                return redirect("traceability:inspection-detail", pk=inspection.pk)
        return render(
            request,
            self.template_name,
            {"form": form, "inspection": self.inspection},
            status=400,
        )


class QualityInspectionCreateView(QualityInspectionFormView):
    """Crea una inspección de calidad en estado borrador."""


class QualityInspectionUpdateView(QualityInspectionFormView):
    def get_object(self):
        inspection = get_object_or_404(
            QualityInspection,
            pk=self.kwargs["pk"],
            warehouse__in=visible_warehouses(
                self.request.user,
                minimum_level=WarehouseUserAccess.AccessLevel.OPERATE,
            ),
        )
        if inspection.status != QualityInspection.Status.DRAFT:
            raise PermissionDenied("Las inspecciones publicadas no pueden editarse.")
        return inspection


class QualityInspectionDetailView(BusinessPermissionRequiredMixin, DetailView):
    permission_required = "traceability.view_qualityinspection"
    model = QualityInspection
    template_name = "traceability/inspection_detail.html"
    context_object_name = "inspection"

    def get_queryset(self):
        visible_warehouse_ids = visible_warehouses(
            self.request.user,
            minimum_level=WarehouseUserAccess.AccessLevel.VIEW,
        ).values("pk")
        return (
            QualityInspection.objects.select_related(
                "batch__product",
                "serial_number__product",
                "warehouse",
                "location",
                "inspected_by",
                "posted_by",
                "generated_movement",
            )
            .filter(warehouse_id__in=visible_warehouse_ids)
            .prefetch_related("traceability_audit_events__actor")
        )

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context["reverse_form"] = ReverseQualityInspectionForm()
        return context


class QualityInspectionPostView(BusinessPermissionRequiredMixin, View):
    permission_required = "traceability.post_quality_inspection"

    def post(self, request, pk: int) -> HttpResponse:
        try:
            result = post_quality_inspection(pk, request.user)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.info(
                request,
                "La inspección ya estaba publicada."
                if result.already_posted
                else "Decisión de calidad publicada correctamente.",
            )
        return redirect("traceability:inspection-detail", pk=pk)


class QualityInspectionReverseView(BusinessPermissionRequiredMixin, View):
    permission_required = "traceability.reverse_quality_inspection"

    def post(self, request, pk: int) -> HttpResponse:
        form = ReverseQualityInspectionForm(request.POST)
        if not form.is_valid():
            messages.error(request, "La reversión requiere un motivo válido.")
            return redirect("traceability:inspection-detail", pk=pk)
        try:
            reverse_quality_inspection(pk, request.user, form.cleaned_data["reason"])
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.success(request, "Decisión de calidad revertida correctamente.")
        return redirect("traceability:inspection-detail", pk=pk)


class FefoView(BusinessPermissionRequiredMixin, View):
    permission_required = "traceability.view_fefo"
    template_name = "traceability/fefo.html"

    def get(self, request) -> HttpResponse:
        form = FefoSuggestionForm(request.GET or None, actor=request.user)
        suggestion = None
        if request.GET and form.is_valid():
            suggestion = suggest_fefo_allocation(actor=request.user, **form.cleaned_data)
            record_traceability_event(
                TraceabilityAuditEvent.EventType.FEFO_PREVIEWED,
                actor=request.user,
                metadata={
                    "product": form.cleaned_data["product"].code,
                    "warehouse": form.cleaned_data["warehouse"].code,
                    "requested": str(form.cleaned_data["quantity"]),
                    "missing": str(suggestion.missing_quantity),
                },
            )
        return render(request, self.template_name, {"form": form, "suggestion": suggestion})
