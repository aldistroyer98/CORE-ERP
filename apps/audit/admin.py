from django.contrib import admin

from .models import SecurityAuditEvent


@admin.register(SecurityAuditEvent)
class SecurityAuditEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "event_type", "actor", "target_user", "ip_address")
    list_filter = ("event_type", "created_at")
    search_fields = ("actor__username", "target_user__username", "ip_address")
    readonly_fields = (
        "created_at",
        "event_type",
        "actor",
        "target_user",
        "ip_address",
        "user_agent",
        "metadata",
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False
