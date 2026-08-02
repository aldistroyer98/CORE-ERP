from django.urls import path

from .views import (
    CommercialRequestAuditListView,
    FulfillmentAuditListView,
    InventoryAuditListView,
    MasterDataAuditListView,
    ReservationAuditListView,
    SecurityAuditDetailView,
    SecurityAuditListView,
    TraceabilityAuditListView,
)

app_name = "audit"

urlpatterns = [
    path("audit/fulfillment/", FulfillmentAuditListView.as_view(), name="fulfillment-list"),
    path("audit/reservations/", ReservationAuditListView.as_view(), name="reservation-list"),
    path(
        "audit/commercial-requests/",
        CommercialRequestAuditListView.as_view(),
        name="commercial-request-list",
    ),
    path("security/audit/", SecurityAuditListView.as_view(), name="list"),
    path("security/audit/<int:pk>/", SecurityAuditDetailView.as_view(), name="detail"),
    path("audit/master-data/", MasterDataAuditListView.as_view(), name="master-data-list"),
    path("audit/inventory/", InventoryAuditListView.as_view(), name="inventory-list"),
    path(
        "audit/traceability/",
        TraceabilityAuditListView.as_view(),
        name="traceability-list",
    ),
]
