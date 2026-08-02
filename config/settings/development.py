from .base import *  # noqa: F403
from .base import get_bool_env

DEBUG = get_bool_env("DJANGO_DEBUG", default=True)

EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
