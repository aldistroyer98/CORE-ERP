from django.shortcuts import redirect
from django.urls import Resolver404, resolve


class MustChangePasswordMiddleware:
    """Restrict temporary-password sessions to password change and logout."""

    allowed_url_names = {
        "users:password_change",
        "users:logout",
        "common:health",
    }

    def __init__(self, get_response) -> None:
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user and user.is_authenticated and user.must_change_password:
            try:
                match = resolve(request.path_info)
            except Resolver404:
                return redirect("users:password_change")
            view_name = f"{match.namespace}:{match.url_name}" if match.namespace else match.url_name
            if view_name not in self.allowed_url_names:
                return redirect("users:password_change")
        return self.get_response(request)
