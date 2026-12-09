"""PaySplit API settings. All secrets come from environment variables (see .env.example)."""
from datetime import timedelta
from pathlib import Path

import dj_database_url
from decouple import Csv, config

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = config("DJANGO_SECRET_KEY")
DEBUG = config("DEBUG", default=False, cast=bool)
ALLOWED_HOSTS = config("ALLOWED_HOSTS", default="localhost,127.0.0.1", cast=Csv())
CSRF_TRUSTED_ORIGINS = config("CSRF_TRUSTED_ORIGINS", default="", cast=Csv())

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # third party
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "drf_spectacular",
    "corsheaders",
    "anymail",
    # local
    "apps.core",
    "apps.accounts",
    "apps.audit",
    "apps.ledger",
    "apps.kyc",
    "apps.payments",
    "apps.wallets",
    "apps.beneficiaries",
    "apps.splits",
    "apps.transactions",
    "apps.notifications",
    "apps.adminpanel",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "apps.core.middleware.RequestIdMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": dj_database_url.parse(
        config("DATABASE_URL", default="postgresql://paysplit:paysplit@localhost:5432/paysplit"),
        conn_max_age=60,
    )
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Africa/Lagos"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# --- REST framework -------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework_simplejwt.authentication.JWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_PAGINATION_CLASS": "apps.core.pagination.StandardPagination",
    "EXCEPTION_HANDLER": "apps.core.exceptions.api_exception_handler",
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.ScopedRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "user": "120/min",
        "anon": "30/min",
        "auth": "10/min",
        "otp": "5/hour",
        "money": "20/min",
    },
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=config("JWT_ACCESS_MINUTES", default=15, cast=int)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
    "USER_ID_FIELD": "id",
}

SPECTACULAR_SETTINGS = {
    "TITLE": "PaySplit API",
    "DESCRIPTION": (
        "PaySplit backend API.\n\n"
        "* **Money** is always integer minor units (kobo): `amount_minor` + `currency`.\n"
        "* **Percentages** are basis points: `percentage_bps` (1000 = 10%).\n"
        "* **Errors**: `{\"error\": {\"code\", \"message\", \"details\"}}`.\n"
        "* **Auth**: `Authorization: Bearer <access>`.\n"
        "* Money-moving POSTs require an `Idempotency-Key` header."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "ENUM_NAME_OVERRIDES": {
        "WalletCategoryEnum": "apps.wallets.models.WalletCategory.choices",
        "BeneficiaryCategoryEnum": "apps.beneficiaries.models.BeneficiaryCategory.choices",
        "KycStatusEnum": "apps.kyc.models.KycStatus.choices",
        "KycStageStatusEnum": [
            ("pending", "Pending"),
            ("passed", "Passed"),
            ("failed", "Failed"),
            ("pending_review", "Pending review"),
        ],
        "SalaryPaymentStatusEnum": [
            ("pending", "Pending"),
            ("confirmed", "Confirmed"),
            ("failed", "Failed"),
        ],
        "SalaryAccountStatusEnum": [
            ("pending", "Pending"),
            ("active", "Active"),
            ("failed", "Failed"),
        ],
        "SplitRuleStatusEnum": [
            ("draft", "Draft"),
            ("active", "Active"),
            ("paused", "Paused"),
        ],
        "SplitExecutionStatusEnum": [
            ("pending", "Pending"),
            ("successful", "Successful"),
            ("partially_completed", "Partially Completed"),
            ("failed", "Failed"),
        ],
        "SplitAllocationStatusEnum": [
            ("successful", "Successful"),
            ("pending", "Pending"),
            ("failed", "Failed"),
            ("skipped", "Skipped"),
        ],
        "TransactionStatusEnum": [
            ("pending", "Pending"),
            ("success", "Success"),
            ("failed", "Failed"),
            ("retrying", "Retrying"),
            ("reversed", "Reversed"),
        ],
        "AdminPayinRunStatusEnum": [
            ("awaiting_payment", "Awaiting provider confirmation"),
            ("confirmed", "Pay-in confirmed"),
            ("split_completed", "Split completed"),
            ("failed", "Failed"),
        ],
    },
}

CORS_ALLOWED_ORIGINS = config("CORS_ALLOWED_ORIGINS", default="", cast=Csv())

# --- Providers ------------------------------------------------------------
PAYSTACK_SECRET_KEY = config("PAYSTACK_SECRET_KEY", default="")
PAYSTACK_BASE_URL = config("PAYSTACK_BASE_URL", default="https://api.paystack.co")
PAYSTACK_DVA_PREFERRED_BANK = config("PAYSTACK_DVA_PREFERRED_BANK", default="test-bank")
PAYSTACK_STARTER_SANDBOX_FALLBACK = config("PAYSTACK_STARTER_SANDBOX_FALLBACK", default=True, cast=bool)
DOJAH_APP_ID = config("DOJAH_APP_ID", default="")
DOJAH_SECRET_KEY = config("DOJAH_SECRET_KEY", default="")
DOJAH_BASE_URL = config("DOJAH_BASE_URL", default="https://sandbox.dojah.io")

FIELD_ENCRYPTION_KEY = config("FIELD_ENCRYPTION_KEY", default="")
CRON_SECRET = config("CRON_SECRET", default="")
FRONTEND_URL = config("FRONTEND_URL", default="http://localhost:3000")

# --- Email ----------------------------------------------------------------
EMAIL_BACKEND = config("EMAIL_BACKEND", default="anymail.backends.brevo.EmailBackend")
ANYMAIL = {"BREVO_API_KEY": config("BREVO_API_KEY", default="")}
DEFAULT_FROM_EMAIL = config("DEFAULT_FROM_EMAIL", default="PaySplit <no-reply@example.com>")

# --- Business limits (kobo) -----------------------------------------------
CURRENCY = "NGN"
LIMITS = {
    "verified": {"per_transfer": 100_000_000, "daily_outflow": 500_000_000},  # ₦1m / ₦5m
    "unverified": {"per_transfer": 0, "daily_outflow": 0},
}
EMAIL_VERIFICATION_TTL_HOURS = 24
PASSWORD_RESET_TTL_MINUTES = 30

# --- Security -------------------------------------------------------------
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = config("SECURE_SSL_REDIRECT", default=not DEBUG, cast=bool)
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_HSTS_SECONDS = 0 if DEBUG else 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
SECURE_HSTS_PRELOAD = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
ADMIN_URL = config("ADMIN_URL", default="ops-admin/")

# --- Logging (structured JSON, PII redacted) --------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "request_id": {"()": "apps.core.logging.RequestIdFilter"},
        "redact": {"()": "apps.core.logging.RedactingFilter"},
    },
    "formatters": {
        "json": {
            "()": "pythonjsonlogger.json.JsonFormatter",
            "fmt": "%(asctime)s %(levelname)s %(name)s %(message)s %(request_id)s",
        }
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "json", "filters": ["request_id", "redact"]}
    },
    "root": {"handlers": ["console"], "level": config("LOG_LEVEL", default="INFO")},
}

# --- Sentry -----------------------------------------------------------------
SENTRY_DSN = config("SENTRY_DSN", default="")
if SENTRY_DSN:
    import sentry_sdk
    from sentry_sdk.consts import DEFAULT_OPTIONS
    from sentry_sdk.integrations.django import DjangoIntegration

    _sentry_kwargs = {
        "dsn": SENTRY_DSN,
        "integrations": [DjangoIntegration()],
        "traces_sample_rate": 0.1,
        "environment": config("SENTRY_ENVIRONMENT", default="development"),
    }
    if "data_collection" in DEFAULT_OPTIONS:
        _sentry_kwargs["data_collection"] = {
            "user_info": False,
            "cookies": {"mode": "off"},
            "http_bodies": [],
        }
    else:
        _sentry_kwargs["send_default_pii"] = False

    sentry_sdk.init(**_sentry_kwargs)
