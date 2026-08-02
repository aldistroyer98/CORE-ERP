from django.urls import path

from . import views

app_name = "traceability"

urlpatterns = [
    path("traceability/", views.TraceabilityDashboardView.as_view(), name="dashboard"),
    path("traceability/batches/", views.BatchListView.as_view(), name="batch-list"),
    path("traceability/batches/new/", views.BatchCreateView.as_view(), name="batch-create"),
    path(
        "traceability/batches/<int:pk>/",
        views.BatchDetailView.as_view(),
        name="batch-detail",
    ),
    path(
        "traceability/batches/<int:pk>/edit/",
        views.BatchUpdateView.as_view(),
        name="batch-edit",
    ),
    path(
        "traceability/batches/<int:pk>/activate/",
        views.BatchActivateView.as_view(),
        name="batch-activate",
    ),
    path(
        "traceability/batches/<int:pk>/deactivate/",
        views.BatchDeactivateView.as_view(),
        name="batch-deactivate",
    ),
    path(
        "traceability/batches/<int:pk>/history/",
        views.BatchHistoryView.as_view(),
        name="batch-history",
    ),
    path("traceability/serials/", views.SerialListView.as_view(), name="serial-list"),
    path("traceability/serials/new/", views.SerialCreateView.as_view(), name="serial-create"),
    path(
        "traceability/serials/<int:pk>/",
        views.SerialDetailView.as_view(),
        name="serial-detail",
    ),
    path(
        "traceability/serials/<int:pk>/edit/",
        views.SerialUpdateView.as_view(),
        name="serial-edit",
    ),
    path(
        "traceability/serials/<int:pk>/activate/",
        views.SerialActivateView.as_view(),
        name="serial-activate",
    ),
    path(
        "traceability/serials/<int:pk>/deactivate/",
        views.SerialDeactivateView.as_view(),
        name="serial-deactivate",
    ),
    path(
        "traceability/serials/<int:pk>/history/",
        views.SerialHistoryView.as_view(),
        name="serial-history",
    ),
    path("traceability/fefo/", views.FefoView.as_view(), name="fefo"),
    path(
        "quality/inspections/",
        views.QualityInspectionListView.as_view(),
        name="inspection-list",
    ),
    path(
        "quality/inspections/new/",
        views.QualityInspectionCreateView.as_view(),
        name="inspection-create",
    ),
    path(
        "quality/inspections/<int:pk>/",
        views.QualityInspectionDetailView.as_view(),
        name="inspection-detail",
    ),
    path(
        "quality/inspections/<int:pk>/edit/",
        views.QualityInspectionUpdateView.as_view(),
        name="inspection-edit",
    ),
    path(
        "quality/inspections/<int:pk>/post/",
        views.QualityInspectionPostView.as_view(),
        name="inspection-post",
    ),
    path(
        "quality/inspections/<int:pk>/reverse/",
        views.QualityInspectionReverseView.as_view(),
        name="inspection-reverse",
    ),
]
