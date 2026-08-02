from django.urls import path

from .views import (
    DeliverShipmentView,
    DeliveryEvidenceView,
    DispatchShipmentView,
    PrepareShipmentView,
    ShipmentCreateView,
    ShipmentDetailView,
    ShipmentListView,
)

app_name = "shipping"

urlpatterns = [
    path("shipping/", ShipmentListView.as_view(), name="list"),
    path("shipping/new/<int:fulfillment_id>/", ShipmentCreateView.as_view(), name="create"),
    path("shipping/<int:pk>/", ShipmentDetailView.as_view(), name="detail"),
    path("shipping/<int:pk>/prepare/", PrepareShipmentView.as_view(), name="prepare"),
    path("shipping/<int:pk>/dispatch/", DispatchShipmentView.as_view(), name="dispatch"),
    path("shipping/<int:pk>/deliver/", DeliverShipmentView.as_view(), name="deliver"),
    path("shipping/<int:pk>/evidence/", DeliveryEvidenceView.as_view(), name="evidence"),
]
