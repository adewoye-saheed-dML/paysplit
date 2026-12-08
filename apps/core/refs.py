"""Unique reference generator for transactions, executions, transfers."""
import secrets
from django.utils import timezone


def generate_reference(prefix: str) -> str:
    stamp = timezone.now().strftime("%Y%m%d")
    rand = secrets.token_hex(4).upper()
    return f"{prefix}-{stamp}-{rand}"
