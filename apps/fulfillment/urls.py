from django.urls import path

from . import views

app_name = "fulfillment"

urlpatterns = [
    path("fulfillment/", views.FulfillmentOrderListView.as_view(), name="list"),
    path("fulfillment/pending/", views.PendingFulfillmentListView.as_view(), name="pending"),
    path("fulfillment/<int:pk>/", views.FulfillmentOrderDetailView.as_view(), name="detail"),
    path(
        "orders/<int:pk>/release-to-warehouse/",
        views.ReleaseRequestToWarehouseView.as_view(),
        name="release-to-warehouse",
    ),
    path("picking/", views.PickingListView.as_view(), name="picking-list"),
    path("picking/mine/", views.MyPickingListView.as_view(), name="picking-mine"),
    path("picking/<int:pk>/", views.PickingDetailView.as_view(), name="picking-detail"),
    path("picking/<int:pk>/assign/", views.AssignPickingView.as_view(), name="picking-assign"),
    path("picking/<int:pk>/start/", views.StartPickingView.as_view(), name="picking-start"),
    path("picking/<int:pk>/record/", views.RecordPickingView.as_view(), name="picking-record"),
    path(
        "picking/<int:pk>/complete/",
        views.CompletePickingView.as_view(),
        name="picking-complete",
    ),
    path("picking/<int:pk>/verify/", views.VerifyPickingView.as_view(), name="picking-verify"),
    path(
        "picking/<int:pk>/discrepancy/",
        views.PickingDiscrepancyView.as_view(),
        name="picking-discrepancy",
    ),
    path(
        "picking/<int:pk>/reopen/",
        views.ReopenPickingView.as_view(),
        name="picking-reopen",
    ),
    path(
        "fulfillment/<int:pk>/new-picking-wave/",
        views.CreatePickingWaveView.as_view(),
        name="new-picking-wave",
    ),
    path("packing/<int:pk>/", views.PackingDetailView.as_view(), name="packing"),
    path(
        "packing/<int:pk>/packages/new/",
        views.CreatePackageView.as_view(),
        name="package-create",
    ),
    path("packages/<int:pk>/", views.PackageDetailView.as_view(), name="package-detail"),
    path(
        "packages/<int:pk>/items/add/",
        views.AddPackageItemView.as_view(),
        name="package-item-add",
    ),
    path(
        "packages/<int:pk>/items/<int:item_pk>/remove/",
        views.RemovePackageItemView.as_view(),
        name="package-item-remove",
    ),
    path("packages/<int:pk>/seal/", views.SealPackageView.as_view(), name="package-seal"),
    path("packages/<int:pk>/reopen/", views.ReopenPackageView.as_view(), name="package-reopen"),
    path(
        "fulfillment/<int:pk>/complete-packing/",
        views.CompletePackingView.as_view(),
        name="packing-complete",
    ),
    path(
        "fulfillment/<int:pk>/cancel/",
        views.CancelFulfillmentView.as_view(),
        name="cancel",
    ),
    path("fulfillment/<int:pk>/close/", views.CloseFulfillmentView.as_view(), name="close"),
]
