from django.core.exceptions import ImproperlyConfigured


def validate_production_settings(
    *,
    debug: bool,
    secret_key: str,
    unsafe_secret_key: str,
    allowed_hosts: list[str],
    csrf_trusted_origins: list[str],
) -> None:
    """Refuse unsafe or incomplete production settings."""
    errors: list[str] = []

    if debug:
        errors.append("DJANGO_DEBUG debe ser false en producción")
    if secret_key == unsafe_secret_key or len(secret_key) < 50:
        errors.append("DJANGO_SECRET_KEY debe ser segura y tener al menos 50 caracteres")
    if not allowed_hosts:
        errors.append("DJANGO_ALLOWED_HOSTS no puede estar vacío")
    if not csrf_trusted_origins:
        errors.append("DJANGO_CSRF_TRUSTED_ORIGINS no puede estar vacío")

    if errors:
        raise ImproperlyConfigured("; ".join(errors))
