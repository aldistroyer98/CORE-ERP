from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


@admin.register(User)
class CoreUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (
        (
            "CORE ERP",
            {
                "fields": (
                    "employee_code",
                    "phone",
                    "job_title",
                    "must_change_password",
                    "updated_at",
                )
            },
        ),
    )
    add_fieldsets = UserAdmin.add_fieldsets + (
        (
            "CORE ERP",
            {"fields": ("employee_code", "phone", "job_title", "must_change_password")},
        ),
    )
    readonly_fields = ("last_login", "date_joined", "updated_at")
    list_display = (
        "username",
        "employee_code",
        "email",
        "is_active",
        "is_staff",
        "must_change_password",
    )
    search_fields = ("username", "first_name", "last_name", "email", "employee_code")
