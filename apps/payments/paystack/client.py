"""Low-level HTTP client for Paystack API. Never logs secrets or account numbers."""
import logging
import time

import requests
from django.conf import settings

from apps.core.exceptions import ProviderUnavailable
from apps.payments.ports import ProviderError, ProviderTimeout

logger = logging.getLogger(__name__)


class PaystackClient:
    def __init__(self, secret_key: str | None = None, base_url: str | None = None):
        self.base_url = (base_url or settings.PAYSTACK_BASE_URL).rstrip("/")
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {secret_key or settings.PAYSTACK_SECRET_KEY}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
        )

    def request(self, method: str, path: str, *, params=None, json_body=None) -> dict | list:
        url = f"{self.base_url}{path}"
        started = time.monotonic()
        try:
            resp = self.session.request(method, url, params=params, json=json_body, timeout=(5, 25))
        except (requests.Timeout, requests.ConnectionError) as exc:
            logger.warning("paystack_timeout", extra={"method": method, "path": path, "error": str(exc)})
            raise ProviderTimeout(str(exc)) from exc

        elapsed_ms = int((time.monotonic() - started) * 1000)
        logger.info(
            "paystack_http",
            extra={"method": method, "path": path, "status": resp.status_code, "elapsed_ms": elapsed_ms},
        )

        if resp.status_code >= 500:
            raise ProviderUnavailable("Paystack is temporarily unavailable.")

        try:
            body = resp.json()
        except ValueError as exc:
            raise ProviderUnavailable("Invalid response from Paystack.") from exc

        if not body.get("status"):
            raise ProviderError(
                str(body.get("message") or "Paystack request failed."),
                status=resp.status_code,
                body=body,
            )
        return body.get("data")
