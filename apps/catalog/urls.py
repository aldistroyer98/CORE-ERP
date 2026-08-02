from django.urls import path

from . import views

app_name = "catalog"

urlpatterns = [
    path("catalog/categories/", views.CategoryListView.as_view(), name="category-list"),
    path("catalog/categories/new/", views.CategoryCreateView.as_view(), name="category-create"),
    path(
        "catalog/categories/<int:pk>/edit/",
        views.CategoryUpdateView.as_view(),
        name="category-edit",
    ),
    path(
        "catalog/categories/<int:pk>/activate/",
        views.CategoryActiveView.as_view(),
        name="category-activate",
    ),
    path(
        "catalog/categories/<int:pk>/deactivate/",
        views.CategoryDeactivateView.as_view(),
        name="category-deactivate",
    ),
    path("catalog/brands/", views.BrandListView.as_view(), name="brand-list"),
    path("catalog/brands/new/", views.BrandCreateView.as_view(), name="brand-create"),
    path("catalog/brands/<int:pk>/edit/", views.BrandUpdateView.as_view(), name="brand-edit"),
    path(
        "catalog/brands/<int:pk>/activate/", views.BrandActiveView.as_view(), name="brand-activate"
    ),
    path(
        "catalog/brands/<int:pk>/deactivate/",
        views.BrandDeactivateView.as_view(),
        name="brand-deactivate",
    ),
    path("catalog/units/", views.UnitListView.as_view(), name="unit-list"),
    path("catalog/units/new/", views.UnitCreateView.as_view(), name="unit-create"),
    path("catalog/units/<int:pk>/edit/", views.UnitUpdateView.as_view(), name="unit-edit"),
    path("catalog/units/<int:pk>/activate/", views.UnitActiveView.as_view(), name="unit-activate"),
    path(
        "catalog/units/<int:pk>/deactivate/",
        views.UnitDeactivateView.as_view(),
        name="unit-deactivate",
    ),
    path("catalog/products/", views.ProductListView.as_view(), name="product-list"),
    path("catalog/products/new/", views.ProductCreateView.as_view(), name="product-create"),
    path("catalog/products/<int:pk>/", views.ProductDetailView.as_view(), name="product-detail"),
    path("catalog/products/<int:pk>/edit/", views.ProductUpdateView.as_view(), name="product-edit"),
    path(
        "catalog/products/<int:pk>/activate/",
        views.ProductActiveView.as_view(),
        name="product-activate",
    ),
    path(
        "catalog/products/<int:pk>/deactivate/",
        views.ProductDeactivateView.as_view(),
        name="product-deactivate",
    ),
]
