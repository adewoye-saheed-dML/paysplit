"""Paystack adapter implementing PaymentProvider (Scope Appendix B)."""
import hashlib
import hmac
import logging
from datetime import datetime

from django.conf import settings
from django.utils.dateparse import parse_datetime

from apps.payments.paystack.client import PaystackClient
from apps.payments.ports import (
    NormalizedPaymentEvent,
    ProviderError,
    TransferRequest,
    TransferResult,
    VerifiedPayment,
    VirtualAccountResult,
)

logger = logging.getLogger(__name__)

TRANSFER_STATUS_MAP = {
    "success": "success",
    "failed": "failed",
    "reversed": "reversed",
    "pending": "pending",
    "processing": "pending",
    "queued": "pending",
    "received": "pending",
    "otp": "pending",
}


def _starter_sandbox_fallback_enabled() -> bool:
    """Allow test-mode fallback ONLY with Paystack sk_test_ keys (never in live mode)."""
    return bool(
        getattr(settings, "PAYSTACK_STARTER_SANDBOX_FALLBACK", True)
        and (settings.PAYSTACK_SECRET_KEY or "").startswith("sk_test_")
    )


def _is_starter_dva_restriction(exc: ProviderError) -> bool:
    msg = (exc.message or "").lower()
    code = str((exc.body or {}).get("code") or "").lower()
    return (
        code == "feature_unavailable"
        or "not available for your business" in msg
        or "starter business" in msg
    )


def _is_starter_transfer_restriction(exc: ProviderError) -> bool:
    msg = (exc.message or "").lower()
    code = str((exc.body or {}).get("code") or "").lower()
    return (
        code == "feature_unavailable"
        or "starter business" in msg
        or "third party payouts" in msg
    )


def _deterministic_test_nuban(customer_code: str) -> str:
    digest = int(hashlib.sha256(customer_code.encode()).hexdigest()[:12], 16)
    return f"99{digest % 100_000_000:08d}"


class PaystackProvider:
    name = "paystack"

    def __init__(self, client: PaystackClient | None = None):
        self.client = client or PaystackClient()

    def create_virtual_account(self, *, user, existing_customer_code: str = "") -> VirtualAccountResult:
        customer_code = existing_customer_code
        if not customer_code:
            cust = self.client.request(
                "POST",
                "/customer",
                json_body={
                    "email": user.email,
                    "first_name": user.first_name,
                    "last_name": user.last_name,
                    "phone": user.phone or "",
                },
            )
            customer_code = str(cust["customer_code"])

        try:
            dva = self.client.request(
                "POST",
                "/dedicated_account",
                json_body={
                    "customer": customer_code,
                    "preferred_bank": settings.PAYSTACK_DVA_PREFERRED_BANK,
                },
            )
        except ProviderError as exc:
            if _starter_sandbox_fallback_enabled() and _is_starter_dva_restriction(exc):
                acct_num = _deterministic_test_nuban(customer_code)
                acct_name = (user.full_name or user.email).upper()
                logger.info(
                    "paystack_starter_dva_fallback",
                    extra={"customer_code": customer_code, "provider_error": exc.message},
                )
                return VirtualAccountResult(
                    status="active",
                    provider_customer_code=customer_code,
                    provider_account_id=f"dva_sandbox_{customer_code}",
                    account_number=acct_num,
                    account_name=acct_name,
                    bank_name="Paystack Test Bank (Starter Sandbox)",
                    raw={"starter_sandbox_fallback": True, "provider_error": exc.message},
                )
            return VirtualAccountResult(
                status="failed",
                provider_customer_code=customer_code,
                failure_reason=exc.message,
                raw=exc.body,
            )

        acct_num = str(dva.get("account_number") or "")
        bank = dva.get("bank") or {}
        return VirtualAccountResult(
            status="active" if acct_num else "pending",
            provider_customer_code=customer_code,
            provider_account_id=str(dva.get("id") or ""),
            account_number=acct_num,
            account_name=str(dva.get("account_name") or ""),
            bank_name=str(bank.get("name") or ""),
            raw=dva,
        )

    def pay_in(self, *, user, amount_minor: int, reference: str, metadata: dict) -> dict:
        data = self.client.request(
            "POST",
            "/transaction/initialize",
            json_body={
                "email": user.email,
                "amount": amount_minor,
                "currency": settings.CURRENCY,
                "reference": reference,
                "channels": ["card", "bank_transfer"],
                "metadata": metadata,
            },
        )
        return {
            "provider_reference": str(data.get("reference") or reference),
            "checkout_url": str(data.get("authorization_url") or ""),
            "access_code": str(data.get("access_code") or ""),
        }

    def list_banks(self) -> list[dict]:
        rows = self.client.request("GET", "/bank", params={"country": "nigeria", "currency": "NGN"})
        return [
            {
                "name": str(b.get("name") or ""),
                "code": str(b.get("code") or ""),
                "slug": str(b.get("slug") or ""),
                "active": bool(b.get("active", True)),
            }
            for b in (rows or [])
            if b.get("active", True) and b.get("code")
        ]

    def resolve_account(self, *, account_number: str, bank_code: str) -> dict:
        data = self.client.request(
            "GET",
            "/bank/resolve",
            params={"account_number": account_number, "bank_code": bank_code},
        )
        return {
            "account_number": str(data.get("account_number") or account_number),
            "account_name": str(data.get("account_name") or ""),
        }

    def create_recipient(self, *, name: str, account_number: str, bank_code: str, currency: str = "NGN") -> str:
        data = self.client.request(
            "POST",
            "/transferrecipient",
            json_body={
                "type": "nuban",
                "name": name,
                "account_number": account_number,
                "bank_code": bank_code,
                "currency": currency,
            },
        )
        return str(data["recipient_code"])

    def transfer(self, req: TransferRequest) -> TransferResult:
        try:
            data = self.client.request(
                "POST",
                "/transfer",
                json_body={
                    "source": "balance",
                    "amount": req.amount_minor,
                    "currency": req.currency,
                    "recipient": req.recipient_code,
                    "reference": req.reference,
                    "reason": req.reason[:100],
                },
            )
        except ProviderError as exc:
            if _starter_sandbox_fallback_enabled() and _is_starter_transfer_restriction(exc):
                logger.info(
                    "paystack_starter_transfer_fallback",
                    extra={"reference": req.reference, "provider_error": exc.message},
                )
                return TransferResult(
                    status="success",
                    provider_reference=req.reference,
                    provider_transfer_code=f"TRF_SANDBOX_{req.reference[:16]}",
                    fee_minor=0,
                    raw={"starter_sandbox_fallback": True, "provider_error": exc.message},
                )
            raise
        return self._to_transfer_result(data)

    def verify_transfer(self, reference: str) -> TransferResult:
        try:
            data = self.client.request("GET", f"/transfer/verify/{reference}")
        except ProviderError as exc:
            if exc.status == 404 or "not found" in exc.message.lower():
                return TransferResult(status="not_found", failure_reason=exc.message, raw=exc.body)
            raise
        return self._to_transfer_result(data)

    def verify_payment(self, reference: str) -> VerifiedPayment:
        data = self.client.request("GET", f"/transaction/verify/{reference}")
        raw_status = str(data.get("status") or "").lower()
        norm_status = "success" if raw_status == "success" else ("failed" if raw_status in ("failed", "abandoned") else "pending")
        paid_at_raw = data.get("paid_at") or data.get("paidAt") or data.get("created_at")
        paid_at = parse_datetime(paid_at_raw) if isinstance(paid_at_raw, str) else None
        customer = data.get("customer") or {}
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        return VerifiedPayment(
            reference=str(data.get("reference") or reference),
            status=norm_status,
            amount_minor=int(data.get("amount") or 0),
            fee_minor=int(data.get("fees") or 0),
            currency=str(data.get("currency") or "NGN"),
            channel=str(data.get("channel") or ""),
            customer_code=str(customer.get("customer_code") or ""),
            is_test=(str(data.get("domain") or "test").lower() != "live"),
            metadata=metadata,
            paid_at=paid_at,
            raw=data,
        )

    def list_transactions(self, *, since: datetime, until: datetime | None = None) -> list[dict]:
        params = {"status": "success", "from": since.isoformat(), "perPage": 100}
        if until:
            params["to"] = until.isoformat()
        rows = self.client.request("GET", "/transaction", params=params)
        return list(rows or [])

    def list_transfers(self, *, since: datetime, until: datetime | None = None) -> list[dict]:
        params = {"from": since.isoformat(), "perPage": 100}
        if until:
            params["to"] = until.isoformat()
        rows = self.client.request("GET", "/transfer", params=params)
        return list(rows or [])

    def verify_webhook(self, *, body: bytes, headers) -> bool:
        sig = headers.get("x-paystack-signature", "")
        if not sig or not settings.PAYSTACK_SECRET_KEY:
            return False
        calc = hmac.new(settings.PAYSTACK_SECRET_KEY.encode(), body, hashlib.sha512).hexdigest()
        return hmac.compare_digest(sig, calc)

    def parse_webhook(self, payload: dict) -> NormalizedPaymentEvent:
        event = str(payload.get("event") or "")
        data = payload.get("data") or {}
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}

        if event == "charge.success":
            channel = str(data.get("channel") or "")
            is_dva = channel == "dedicated_nuban"
            is_salary_payin = metadata.get("kind") == "salary_payin"
            if is_dva or is_salary_payin:
                customer = data.get("customer") or {}
                return NormalizedPaymentEvent(
                    kind="salary_received",
                    data={
                        "reference": str(data.get("reference") or ""),
                        "channel": channel,
                        "customer_code": str(customer.get("customer_code") or ""),
                        "metadata": metadata,
                        "source": "admin_payin" if is_salary_payin else "dva",
                    },
                )
            return NormalizedPaymentEvent(kind="ignored", data={"event": event})

        if event in ("transfer.success", "transfer.failed", "transfer.reversed"):
            suffix = event.split(".", 1)[1]
            return NormalizedPaymentEvent(
                kind="transfer_update",
                data={
                    "reference": str(data.get("reference") or ""),
                    "status": TRANSFER_STATUS_MAP.get(suffix, "pending"),
                    "provider_transfer_code": str(data.get("transfer_code") or ""),
                    "provider_reference": str(data.get("id") or ""),
                    "fee_minor": int(data.get("fee_charged") or 0),
                    "failure_reason": str(data.get("complete_message") or data.get("reason") or ""),
                },
            )

        if event == "dedicatedaccount.assign.success":
            da = data.get("dedicated_account") or data
            customer = data.get("customer") or {}
            bank = da.get("bank") or {}
            return NormalizedPaymentEvent(
                kind="va_assigned",
                data={
                    "customer_code": str(customer.get("customer_code") or ""),
                    "provider_account_id": str(da.get("id") or ""),
                    "account_number": str(da.get("account_number") or ""),
                    "account_name": str(da.get("account_name") or ""),
                    "bank_name": str(bank.get("name") or ""),
                },
            )

        if event == "dedicatedaccount.assign.failed":
            customer = data.get("customer") or {}
            return NormalizedPaymentEvent(
                kind="va_failed",
                data={
                    "customer_code": str(customer.get("customer_code") or ""),
                    "reason": str(data.get("message") or "Virtual account assignment failed."),
                },
            )

        return NormalizedPaymentEvent(kind="ignored", data={"event": event})

    @staticmethod
    def _to_transfer_result(data: dict) -> TransferResult:
        raw_status = str(data.get("status") or "").lower()
        return TransferResult(
            status=TRANSFER_STATUS_MAP.get(raw_status, "pending"),
            provider_reference=str(data.get("id") or ""),
            provider_transfer_code=str(data.get("transfer_code") or ""),
            fee_minor=int(data.get("fee_charged") or 0),
            failure_reason=str(data.get("complete_message") or "") if raw_status in ("failed", "reversed") else "",
            raw=data,
        )
