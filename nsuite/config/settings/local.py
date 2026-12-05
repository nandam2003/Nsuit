"""Local development settings."""
from .base import *  # noqa: F401, F403

DEBUG = True

INSTALLED_APPS += [  # noqa: F405
    "debug_toolbar",
]

MIDDLEWARE = [
    "debug_toolbar.middleware.DebugToolbarMiddleware",
] + MIDDLEWARE  # noqa: F405

INTERNAL_IPS = ["127.0.0.1"]

# In development, always use CGST+SGST (AP seller) — override per-request via state_code
# Email backend
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
