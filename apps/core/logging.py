"""Logging filters: request-id injection and redaction of secrets / PII."""
import contextvars
import logging
import re

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")

SENSITIVE_KEYS = {
    "password", "confirm_password", "current_password", "token", "access", "refresh",
    "authorization", "bvn", "nin", "id_number", "account_number", "selfie_image", "secret",
}
_LONG_DIGITS = re.compile(r"\b\d{10,11}\b")  # NUBAN account numbers / BVN / NIN


class RequestIdFilter(logging.Filter):
    def filter(self, record):
        record.request_id = request_id_var.get()
        return True


def _scrub(value):
    if isinstance(value, dict):
        return {k: ("[REDACTED]" if str(k).lower() in SENSITIVE_KEYS else _scrub(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_scrub(v) for v in value)
    if isinstance(value, str):
        return _LONG_DIGITS.sub("[REDACTED]", value)
    return value


class RedactingFilter(logging.Filter):
    def filter(self, record):
        if isinstance(record.msg, str):
            record.msg = _LONG_DIGITS.sub("[REDACTED]", record.msg)
        if record.args:
            record.args = _scrub(record.args)
        for key in list(record.__dict__):
            if key.lower() in SENSITIVE_KEYS:
                record.__dict__[key] = "[REDACTED]"
        return True
