from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.contrib.auth.views import (
    LoginView,
    LogoutView,
    PasswordChangeDoneView,
    PasswordChangeView,
    redirect_to_login,
)
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, resolve_url
from django.urls import reverse_lazy
from django.views import View
from django.views.generic import FormView, ListView

from apps.audit.models import SecurityAuditEvent
from apps.audit.services import record_security_event

from .constants import CANONICAL_ROLES
from .forms import (
    CoreAuthenticationForm,
    CorePasswordChangeForm,
    ProfileForm,
    RoleAssignmentForm,
    UserCreateForm,
    UserUpdateForm,
)
from .models import User
from .services import assign_roles, create_user, set_user_active, update_user


class BusinessPermissionRequiredMixin(LoginRequiredMixin, PermissionRequiredMixin):
    raise_exception = True

    def handle_no_permission(self) -> HttpResponse:
        if not self.request.user.is_authenticated:
            return redirect_to_login(
                self.request.get_full_path(),
                resolve_url("users:login"),
                self.redirect_field_name,
            )
        raise PermissionDenied


class CoreLoginView(LoginView):
    template_name = "registration/login.html"
    authentication_form = CoreAuthenticationForm
    redirect_authenticated_user = True


class CoreLogoutView(LogoutView):
    next_page = reverse_lazy("users:login")


class ProfileView(LoginRequiredMixin, FormView):
    template_name = "users/profile.html"
    form_class = ProfileForm
    success_url = reverse_lazy("users:profile")

    def get_form_kwargs(self) -> dict:
        kwargs = super().get_form_kwargs()
        kwargs["instance"] = self.request.user
        return kwargs

    def form_valid(self, form) -> HttpResponse:
        changed_fields = list(form.changed_data)
        user = form.save()
        record_security_event(
            SecurityAuditEvent.EventType.USER_UPDATED,
            request=self.request,
            actor=user,
            target_user=user,
            metadata={"changed_fields": changed_fields, "source": "profile"},
        )
        messages.success(self.request, "Tu perfil fue actualizado.")
        return super().form_valid(form)


class CorePasswordChangeView(LoginRequiredMixin, PasswordChangeView):
    template_name = "registration/password_change_form.html"
    form_class = CorePasswordChangeForm
    success_url = reverse_lazy("users:password_change_done")

    def form_valid(self, form) -> HttpResponse:
        response = super().form_valid(form)
        self.request.user.must_change_password = False
        self.request.user.save(update_fields=("must_change_password", "updated_at"))
        record_security_event(
            SecurityAuditEvent.EventType.PASSWORD_CHANGED,
            request=self.request,
            actor=self.request.user,
            target_user=self.request.user,
        )
        messages.success(self.request, "Tu contraseña fue actualizada.")
        return response


class CorePasswordChangeDoneView(LoginRequiredMixin, PasswordChangeDoneView):
    template_name = "registration/password_change_done.html"


class UserListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "users.manage_users"
    model = User
    template_name = "users/user_list.html"
    context_object_name = "users"
    paginate_by = 20

    def get_queryset(self):
        queryset = User.objects.prefetch_related("groups").order_by("username")
        search = self.request.GET.get("q", "").strip()
        if search:
            queryset = queryset.filter(
                Q(username__icontains=search)
                | Q(first_name__icontains=search)
                | Q(last_name__icontains=search)
                | Q(email__icontains=search)
                | Q(employee_code__icontains=search)
            )
        active = self.request.GET.get("active", "")
        if active in {"true", "false"}:
            queryset = queryset.filter(is_active=active == "true")
        role = self.request.GET.get("role", "")
        if role in CANONICAL_ROLES:
            queryset = queryset.filter(groups__name=role)
        return queryset.distinct()

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        pagination_params = self.request.GET.copy()
        pagination_params.pop("page", None)
        context["canonical_roles"] = CANONICAL_ROLES
        context["pagination_query"] = pagination_params.urlencode()
        context["filters"] = {
            "q": self.request.GET.get("q", ""),
            "active": self.request.GET.get("active", ""),
            "role": self.request.GET.get("role", ""),
        }
        return context


class UserCreateView(BusinessPermissionRequiredMixin, FormView):
    permission_required = "users.manage_users"
    template_name = "users/user_form.html"
    form_class = UserCreateForm
    success_url = reverse_lazy("users:list")
    extra_context = {"page_title": "Crear usuario", "submit_label": "Crear usuario"}

    def form_valid(self, form) -> HttpResponse:
        try:
            create_user(
                actor=self.request.user,
                cleaned_data=dict(form.cleaned_data),
                request=self.request,
            )
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        messages.success(self.request, "Usuario creado con contraseña temporal.")
        return super().form_valid(form)


class UserUpdateView(BusinessPermissionRequiredMixin, FormView):
    permission_required = "users.manage_users"
    template_name = "users/user_form.html"
    form_class = UserUpdateForm
    success_url = reverse_lazy("users:list")

    def _load_target_user(self) -> None:
        self.target_user = get_object_or_404(User, pk=self.kwargs["pk"])
        if self.target_user.is_superuser:
            raise PermissionDenied("Los superusuarios solo se administran por canales técnicos.")

    def get(self, request, *args, **kwargs):
        self._load_target_user()
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self._load_target_user()
        return super().post(request, *args, **kwargs)

    def get_form_kwargs(self) -> dict:
        kwargs = super().get_form_kwargs()
        kwargs["instance"] = self.target_user
        return kwargs

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "page_title": f"Editar {self.target_user.display_name}",
                "submit_label": "Guardar cambios",
                "target_user": self.target_user,
            }
        )
        return context

    def form_valid(self, form) -> HttpResponse:
        try:
            update_user(
                actor=self.request.user,
                user_id=self.target_user.pk,
                cleaned_data={field: form.cleaned_data[field] for field in form.Meta.fields},
                request=self.request,
            )
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        messages.success(self.request, "Usuario actualizado.")
        return super().form_valid(form)


class UserRolesView(BusinessPermissionRequiredMixin, FormView):
    permission_required = "users.assign_roles"
    template_name = "users/user_roles.html"
    form_class = RoleAssignmentForm
    success_url = reverse_lazy("users:list")

    def _load_target_user(self) -> None:
        self.target_user = get_object_or_404(User, pk=self.kwargs["pk"])
        if self.target_user.is_superuser:
            raise PermissionDenied("Los superusuarios solo se administran por canales técnicos.")

    def get(self, request, *args, **kwargs):
        self._load_target_user()
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self._load_target_user()
        return super().post(request, *args, **kwargs)

    def get_initial(self) -> dict:
        initial = super().get_initial()
        initial["roles"] = self.target_user.groups.filter(name__in=CANONICAL_ROLES)
        return initial

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context["target_user"] = self.target_user
        return context

    def form_valid(self, form) -> HttpResponse:
        try:
            assign_roles(
                actor=self.request.user,
                user_id=self.target_user.pk,
                roles=form.cleaned_data["roles"],
                request=self.request,
            )
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        messages.success(self.request, "Roles actualizados.")
        return super().form_valid(form)


class UserActiveView(BusinessPermissionRequiredMixin, View):
    permission_required = "users.manage_users"
    active = True

    def post(self, request, pk: int) -> HttpResponse:
        get_object_or_404(User, pk=pk)
        try:
            target = set_user_active(
                actor=request.user,
                user_id=pk,
                active=self.active,
                request=request,
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            action = "activado" if self.active else "desactivado"
            messages.success(request, f"Usuario {target.username} {action}.")
        return redirect("users:list")


class UserActivateView(UserActiveView):
    active = True


class UserDeactivateView(UserActiveView):
    active = False
