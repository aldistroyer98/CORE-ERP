from django.urls import path

from . import views

app_name = "orders"

urlpatterns = [
    path("orders/", views.CommercialRequestListView.as_view(), name="list"),
    path("orders/mine/", views.MyCommercialRequestListView.as_view(), name="mine"),
    path("orders/review/", views.ReviewCommercialRequestListView.as_view(), name="review"),
    path("orders/new/", views.CommercialRequestCreateView.as_view(), name="create"),
    path("orders/<int:pk>/", views.CommercialRequestDetailView.as_view(), name="detail"),
    path("orders/<int:pk>/edit/", views.CommercialRequestUpdateView.as_view(), name="edit"),
    path("orders/<int:pk>/submit/", views.SubmitCommercialRequestView.as_view(), name="submit"),
    path("orders/<int:pk>/assign/", views.AssignCommercialRequestView.as_view(), name="assign"),
    path(
        "orders/<int:pk>/start-review/",
        views.StartReviewCommercialRequestView.as_view(),
        name="start-review",
    ),
    path("orders/<int:pk>/observe/", views.ObserveCommercialRequestView.as_view(), name="observe"),
    path(
        "orders/<int:pk>/resubmit/",
        views.ResubmitCommercialRequestView.as_view(),
        name="resubmit",
    ),
    path("orders/<int:pk>/approve/", views.ApproveCommercialRequestView.as_view(), name="approve"),
    path("orders/<int:pk>/reject/", views.RejectCommercialRequestView.as_view(), name="reject"),
    path("orders/<int:pk>/cancel/", views.CancelCommercialRequestView.as_view(), name="cancel"),
    path(
        "orders/<int:pk>/availability/",
        views.CommercialRequestAvailabilityView.as_view(),
        name="availability",
    ),
]
