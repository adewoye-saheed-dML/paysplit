"""Test settings. Uses TEST_DATABASE_URL (PostgreSQL in CI) or falls back to local SQLite."""
import os

from cryptography.fernet import Fernet

os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-secret-key-not-for-production")
os.environ.setdefault("DEBUG", "True")
os.environ.setdefault("ALLOWED_HOSTS", "localhost,127.0.0.1,testserver")
os.environ.setdefault("PAYSTACK_SECRET_KEY", "sk_test_paysplit_unit_tests")
os.environ.setdefault("DOJAH_APP_ID", "test-app-id")
os.environ.setdefault("DOJAH_SECRET_KEY", "test-dojah-secret")
os.environ.setdefault("FIELD_ENCRYPTION_KEY", Fernet.generate_key().decode())
os.environ.setdefault("CRON_SECRET", "test-cron-secret")
os.environ["SENTRY_DSN"] = ""

from config.settings import *  # noqa: F401, F403, E402
import dj_database_url  # noqa: E402

if os.environ.get("TEST_DATABASE_URL"):
    DATABASES = {"default": dj_database_url.parse(os.environ["TEST_DATABASE_URL"])}
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / ".test_db.sqlite3"}}  # noqa: F405

EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# High throttle limits in tests unless explicitly overridden
REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"] = {  # noqa: F405
    "user": "10000/min",
    "anon": "10000/min",
    "auth": "10000/min",
    "otp": "10000/min",
    "money": "10000/min",
}
SECURE_SSL_REDIRECT = False
