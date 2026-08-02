from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("apps.users.urls")),
    path("", include("apps.audit.urls")),
    path("", include("apps.catalog.urls")),
    path("", include("apps.customers.urls")),
    path("", include("apps.warehouses.urls")),
    path("", include("apps.inventory.urls")),
    path("", include("apps.traceability.urls")),
    path("", include("apps.orders.urls")),
    path("", include("apps.reservations.urls")),
    path("", include("apps.common.urls")),
]
