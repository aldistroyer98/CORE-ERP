from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import resolve_url


class BusinessPermissionRequiredMixin(LoginRequiredMixin, PermissionRequiredMixin):
    """Redirect anonymous users and return 403 to authenticated unauthorized users."""

    raise_exception = True

    def handle_no_permission(self) -> HttpResponse:
        if not self.request.user.is_authenticated:
            return redirect_to_login(
                self.request.get_full_path(),
                resolve_url("users:login"),
                self.redirect_field_name,
            )
        raise PermissionDenied
