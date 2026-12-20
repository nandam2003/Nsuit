"""
NSuit – Base Django Settings
Shared by local.py and production.py.
"""
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from decouple import Config, RepositoryEnv
from decouple import config as default_config

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent.parent
# BASE_DIR = D:\NSuit\nsuite
REPO_DIR = BASE_DIR.parent

_env_local = REPO_DIR / ".env.local"
_env_default = REPO_DIR / ".env"
if _env_local.exists():
    config = Config(RepositoryEnv(str(_env_local)))
elif _env_default.exists():
    config = Config(RepositoryEnv(str(_env_default)))
else:
    config = default_config

# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------
SECRET_KEY = config("SECRET_KEY")
ALLOWED_HOSTS = [
    host.strip() for host in config("ALLOWED_HOSTS", default="localhost").split(",") if host.strip()
]
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in config("CSRF_TRUSTED_ORIGINS", default="").split(",")
    if origin.strip()
]

# ---------------------------------------------------------------------------
# Application definition
# ---------------------------------------------------------------------------
DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

THIRD_PARTY_APPS = [
    "django_htmx",
    "rest_framework",
    "drf_spectacular",
    "django_q",
]

NSUITE_CORE_APPS = [
    "nsuite_core",
]

NMED_APPS = [
    "nmed.tenants",
    "nmed.parties",
    "nmed.catalog",
    "nmed.inventory",
    "nmed.purchasing",
    "nmed.billing",
    "nmed.ledger",
    "nmed.reports",
    "nmed.jobs",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + NSUITE_CORE_APPS + NMED_APPS

# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "nsuite_core.middleware.TenantContextMiddleware",   # ← tenant context
    "django_htmx.middleware.HtmxMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "nsuite_core.context_processors.tenant_context",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# ---------------------------------------------------------------------------
# Database – PostgreSQL (DATABASE_URL for Neon; falls back to DB_* settings)
# ---------------------------------------------------------------------------
DATABASE_URL = config("DATABASE_URL", default="")
if DATABASE_URL:
    _parsed_db = urlparse(DATABASE_URL)
    _db_host = _parsed_db.hostname or ""
    _is_neon_pooled = "-pooler" in _db_host
    _db_options = {
        "connect_timeout": 10,
        **{k: v[0] for k, v in parse_qs(_parsed_db.query).items() if v},
    }
    _db_options.setdefault("sslmode", "require")
    if _is_neon_pooled:
        # Disable psycopg3 server-side prepared statements for PgBouncer transaction pooling.
        _db_options.setdefault("prepare_threshold", None)
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": unquote(_parsed_db.path.lstrip("/")),
            "USER": unquote(_parsed_db.username or ""),
            "PASSWORD": unquote(_parsed_db.password or ""),
            "HOST": _db_host,
            "PORT": str(_parsed_db.port or 5432),
            "CONN_MAX_AGE": 0 if _is_neon_pooled else 300,
            "CONN_HEALTH_CHECKS": True,
            "DISABLE_SERVER_SIDE_CURSORS": True,
            "OPTIONS": _db_options,
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": config("DB_NAME", default="nsuite_dev"),
            "USER": config("DB_USER", default="postgres"),
            "PASSWORD": config("DB_PASSWORD", default=""),
            "HOST": config("DB_HOST", default="localhost"),
            "PORT": config("DB_PORT", default="5432"),
            "CONN_MAX_AGE": 60,
            "OPTIONS": {
                "connect_timeout": 10,
            },
        }
    }

# ---------------------------------------------------------------------------
# Custom User Model
# ---------------------------------------------------------------------------
AUTH_USER_MODEL = "nsuite_core.User"

# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
AUTHENTICATION_BACKENDS = [
    "nsuite_core.auth_backends.EmailOrUsernameBackend",
]
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "/login/"

# ---------------------------------------------------------------------------
# Email (console by default; set EMAIL_HOST or EMAIL_BACKEND in env for SMTP)
# ---------------------------------------------------------------------------
EMAIL_HOST = config("EMAIL_HOST", default="")
EMAIL_BACKEND = config(
    "EMAIL_BACKEND",
    default=(
        "django.core.mail.backends.smtp.EmailBackend"
        if EMAIL_HOST
        else "django.core.mail.backends.console.EmailBackend"
    ),
)
EMAIL_PORT = config("EMAIL_PORT", default=587, cast=int)
EMAIL_HOST_USER = config("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = config("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = config("EMAIL_USE_TLS", default=True, cast=bool)
EMAIL_USE_SSL = config("EMAIL_USE_SSL", default=False, cast=bool)
DEFAULT_FROM_EMAIL = config("DEFAULT_FROM_EMAIL", default="NMed <no-reply@nmed.local>")

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ---------------------------------------------------------------------------
# Internationalisation
# ---------------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# Static & Media Files
# ---------------------------------------------------------------------------
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# ---------------------------------------------------------------------------
# Default Primary Key
# ---------------------------------------------------------------------------
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# DRF & drf-spectacular
# ---------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "nsuite_core.api_auth.TenantJWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.ScopedRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "60/min",
        "user": "120/min",
        "token": "10/min",
        "token_refresh": "20/min",
    },
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

# Per-IP POST rate limits for HTML authentication views: (max_requests, window_seconds).
# For multi-worker production deployments, configure a shared CACHES backend (e.g. Redis).
AUTH_RATE_LIMITS = {
    "login": (10, 60),
    "signup": (5, 300),
    "password_reset": (5, 300),
    "password_reset_confirm": (10, 300),
}

SPECTACULAR_SETTINGS = {
    "TITLE": "NMed API",
    "DESCRIPTION": "Medical Agency Management – REST API",
    "VERSION": "1.0.0",
    "ENUM_NAME_OVERRIDES": {
        "BillingUnit": [
            ("BOX", "Box / Carton"), ("STRIP", "Strip / Sheet"), ("UNIT", "Unit (Tablet/Capsule/ml)"),
        ],
        "InvoicePaymentMode": [
            ("CREDIT", "Credit"), ("CASH", "Cash"), ("UPI", "UPI / Bank Transfer"),
        ],
        "VoucherPaymentMode": [
            ("CASH", "Cash"), ("CHEQUE", "Cheque"), ("UPI", "UPI"), ("NEFT", "NEFT / RTGS"),
            ("IMPS", "IMPS"),
        ],
    },
}

# ---------------------------------------------------------------------------
# django-q2 (Background Jobs)
# ---------------------------------------------------------------------------
Q_CLUSTER = {
    "name": "nsuite",
    "workers": 2,
    "recycle": 500,
    "timeout": 60,
    "retry": 120,
    "queue_limit": 50,
    "bulk": 10,
    "orm": "default",   # Uses PostgreSQL as broker
    "ack_failures": True,
    "max_attempts": 3,
}

# ---------------------------------------------------------------------------
# AWS S3 (optional – PDFs stored locally in dev if not configured)
# ---------------------------------------------------------------------------
AWS_ACCESS_KEY_ID = config("AWS_ACCESS_KEY_ID", default="")
AWS_SECRET_ACCESS_KEY = config("AWS_SECRET_ACCESS_KEY", default="")
AWS_STORAGE_BUCKET_NAME = config("AWS_STORAGE_BUCKET_NAME", default="")
AWS_S3_REGION_NAME = config("AWS_S3_REGION_NAME", default="ap-south-1")
USE_S3 = bool(AWS_ACCESS_KEY_ID and AWS_STORAGE_BUCKET_NAME)

# Local PDF storage fallback
PDF_LOCAL_DIR = BASE_DIR / "media" / "invoices"

# ---------------------------------------------------------------------------
# Sentry (optional)
# ---------------------------------------------------------------------------
SENTRY_DSN = config("SENTRY_DSN", default="")
if SENTRY_DSN:
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration
    sentry_sdk.init(dsn=SENTRY_DSN, integrations=[DjangoIntegration()], traces_sample_rate=0.1)
