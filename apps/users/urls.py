from django.urls import path

from .views import (
    CoreLoginView,
    CoreLogoutView,
    CorePasswordChangeDoneView,
    CorePasswordChangeView,
    ProfileView,
    UserActivateView,
    UserCreateView,
    UserDeactivateView,
    UserListView,
    UserRolesView,
    UserUpdateView,
)

app_name = "users"

urlpatterns = [
    path("accounts/login/", CoreLoginView.as_view(), name="login"),
    path("accounts/logout/", CoreLogoutView.as_view(), name="logout"),
    path("accounts/password/change/", CorePasswordChangeView.as_view(), name="password_change"),
    path(
        "accounts/password/change/done/",
        CorePasswordChangeDoneView.as_view(),
        name="password_change_done",
    ),
    path("profile/", ProfileView.as_view(), name="profile"),
    path("users/", UserListView.as_view(), name="list"),
    path("users/new/", UserCreateView.as_view(), name="create"),
    path("users/<int:pk>/edit/", UserUpdateView.as_view(), name="edit"),
    path("users/<int:pk>/roles/", UserRolesView.as_view(), name="roles"),
    path("users/<int:pk>/activate/", UserActivateView.as_view(), name="activate"),
    path("users/<int:pk>/deactivate/", UserDeactivateView.as_view(), name="deactivate"),
]
