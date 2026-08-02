from django.urls import path

from . import views

app_name = "customers"

urlpatterns = [
    path("customers/", views.CustomerListView.as_view(), name="list"),
    path("customers/new/", views.CustomerCreateView.as_view(), name="create"),
    path("customers/<int:pk>/", views.CustomerDetailView.as_view(), name="detail"),
    path("customers/<int:pk>/edit/", views.CustomerUpdateView.as_view(), name="edit"),
    path("customers/<int:pk>/activate/", views.CustomerActiveView.as_view(), name="activate"),
    path(
        "customers/<int:pk>/deactivate/", views.CustomerDeactivateView.as_view(), name="deactivate"
    ),
    path(
        "customers/<int:customer_pk>/contacts/new/",
        views.ContactCreateView.as_view(),
        name="contact-create",
    ),
    path(
        "customers/<int:customer_pk>/contacts/<int:pk>/edit/",
        views.ContactUpdateView.as_view(),
        name="contact-edit",
    ),
    path(
        "customers/<int:customer_pk>/contacts/<int:pk>/activate/",
        views.ContactActiveView.as_view(),
        name="contact-activate",
    ),
    path(
        "customers/<int:customer_pk>/contacts/<int:pk>/deactivate/",
        views.ContactDeactivateView.as_view(),
        name="contact-deactivate",
    ),
    path(
        "customers/<int:customer_pk>/addresses/new/",
        views.AddressCreateView.as_view(),
        name="address-create",
    ),
    path(
        "customers/<int:customer_pk>/addresses/<int:pk>/edit/",
        views.AddressUpdateView.as_view(),
        name="address-edit",
    ),
    path(
        "customers/<int:customer_pk>/addresses/<int:pk>/activate/",
        views.AddressActiveView.as_view(),
        name="address-activate",
    ),
    path(
        "customers/<int:customer_pk>/addresses/<int:pk>/deactivate/",
        views.AddressDeactivateView.as_view(),
        name="address-deactivate",
    ),
]
