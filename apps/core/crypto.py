"""Field-level encryption for PII (BVN/NIN, bank account numbers)."""
from functools import lru_cache

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


@lru_cache(maxsize=8)
def _fernet_for(key: str) -> Fernet:
    return Fernet(key.encode() if isinstance(key, str) else key)


def _fernet() -> Fernet:
    key = settings.FIELD_ENCRYPTION_KEY
    if not key:
        raise ImproperlyConfigured("FIELD_ENCRYPTION_KEY is not set")
    return _fernet_for(key)


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(token: str) -> str:
    return _fernet().decrypt(token.encode()).decode()


def mask(value_or_last4: str, visible: int = 4) -> str:
    if not value_or_last4:
        return ""
    tail = value_or_last4[-visible:]
    return "*" * 6 + tail
