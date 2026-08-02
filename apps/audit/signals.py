from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from .models import SecurityAuditEvent
from .services import record_security_event


@receiver(user_logged_in, dispatch_uid="core_erp_audit_login_succeeded")
def audit_login_succeeded(sender, request, user, **kwargs) -> None:
    record_security_event(
        SecurityAuditEvent.EventType.LOGIN_SUCCEEDED,
        request=request,
        actor=user,
        target_user=user,
    )


@receiver(user_login_failed, dispatch_uid="core_erp_audit_login_failed")
def audit_login_failed(sender, credentials, request, **kwargs) -> None:
    record_security_event(
        SecurityAuditEvent.EventType.LOGIN_FAILED,
        request=request,
        metadata={"username": credentials.get("username", "")},
    )


@receiver(user_logged_out, dispatch_uid="core_erp_audit_logout")
def audit_logout(sender, request, user, **kwargs) -> None:
    record_security_event(
        SecurityAuditEvent.EventType.LOGOUT,
        request=request,
        actor=user,
        target_user=user,
    )
