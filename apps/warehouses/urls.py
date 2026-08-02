from django.urls import path

from . import views

app_name = "warehouses"

urlpatterns = [
    path("warehouses/", views.WarehouseListView.as_view(), name="list"),
    path("warehouses/new/", views.WarehouseCreateView.as_view(), name="create"),
    path("warehouses/<int:pk>/", views.WarehouseDetailView.as_view(), name="detail"),
    path(
        "warehouses/<int:pk>/access/",
        views.WarehouseAccessListView.as_view(),
        name="access",
    ),
    path("warehouses/<int:pk>/edit/", views.WarehouseUpdateView.as_view(), name="edit"),
    path("warehouses/<int:pk>/activate/", views.WarehouseActiveView.as_view(), name="activate"),
    path(
        "warehouses/<int:pk>/deactivate/",
        views.WarehouseDeactivateView.as_view(),
        name="deactivate",
    ),
    path(
        "warehouses/<int:warehouse_pk>/locations/new/",
        views.LocationCreateView.as_view(),
        name="location-create",
    ),
    path(
        "warehouses/<int:warehouse_pk>/locations/<int:pk>/edit/",
        views.LocationUpdateView.as_view(),
        name="location-edit",
    ),
    path(
        "warehouses/<int:warehouse_pk>/locations/<int:pk>/activate/",
        views.LocationActiveView.as_view(),
        name="location-activate",
    ),
    path(
        "warehouses/<int:warehouse_pk>/locations/<int:pk>/deactivate/",
        views.LocationDeactivateView.as_view(),
        name="location-deactivate",
    ),
    path(
        "users/<int:user_pk>/warehouses/",
        views.UserWarehouseAccessListView.as_view(),
        name="user-access",
    ),
    path(
        "warehouse-access/<int:pk>/change/",
        views.WarehouseAccessUpdateView.as_view(),
        name="access-change",
    ),
    path(
        "warehouse-access/<int:pk>/activate/",
        views.WarehouseAccessActivateView.as_view(),
        name="access-activate",
    ),
    path(
        "warehouse-access/<int:pk>/deactivate/",
        views.WarehouseAccessDeactivateView.as_view(),
        name="access-deactivate",
    ),
]
