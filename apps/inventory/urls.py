from django.urls import path

from . import views

app_name = "inventory"

urlpatterns = [
    path("inventory/", views.InventoryDashboardView.as_view(), name="dashboard"),
    path("inventory/stock/", views.StockListView.as_view(), name="stock-list"),
    path("inventory/movements/", views.MovementListView.as_view(), name="movement-list"),
    path("inventory/movements/new/", views.MovementCreateView.as_view(), name="movement-create"),
    path(
        "inventory/movements/<int:pk>/",
        views.MovementDetailView.as_view(),
        name="movement-detail",
    ),
    path(
        "inventory/movements/<int:pk>/edit/",
        views.MovementUpdateView.as_view(),
        name="movement-edit",
    ),
    path(
        "inventory/movements/<int:pk>/post/",
        views.MovementPostView.as_view(),
        name="movement-post",
    ),
    path(
        "inventory/movements/<int:pk>/reverse/",
        views.MovementReverseView.as_view(),
        name="movement-reverse",
    ),
    path("inventory/ledger/", views.LedgerListView.as_view(), name="ledger-list"),
]
