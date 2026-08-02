from django.urls import path

from . import views

app_name = "reservations"

urlpatterns = [
    path("reservations/", views.StockReservationListView.as_view(), name="list"),
    path("reservations/pending/", views.PendingReservationListView.as_view(), name="pending"),
    path("reservations/<int:pk>/", views.StockReservationDetailView.as_view(), name="detail"),
    path(
        "orders/<int:pk>/reservation-preview/",
        views.ReservationPreviewView.as_view(),
        name="preview",
    ),
    path("orders/<int:pk>/reserve/", views.CreateReservationView.as_view(), name="create"),
    path(
        "reservations/<int:pk>/top-up/",
        views.TopUpReservationView.as_view(),
        name="top-up",
    ),
    path(
        "reservations/<int:pk>/release/",
        views.ReleaseReservationView.as_view(),
        name="release",
    ),
]
