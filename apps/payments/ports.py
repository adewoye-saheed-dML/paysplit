"""Provider-agnostic payment port (Scope Appendix B).

Core domain apps (ledger, splits, transactions) ONLY talk to this interface.
"""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


class ProviderTimeout(Exception):
    """Network/read timeout — outcome at provider is UNKNOWN; reconcile before retrying."""


class ProviderError(Exception):
    """Provider returned an explicit error response (4xx or status=false)."""

    def __init__(self, message: str, *, status: int = 400, body: dict | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.body = body or {}


@dataclass(frozen=True)
class VirtualAccountResult:
    status: str  # "active" | "pending" | "failed"
    provider_customer_code: str
    provider_account_id: str = ""
    account_number: str = ""
    account_name: str = ""
    bank_name: str = ""
    failure_reason: str = ""
    raw: dict = field(default_factory=dict)


@dataclass(frozen=True)
class TransferRequest:
    reference: str  # Deterministic idempotency reference reused on every retry
    amount_minor: int
    currency: str
    recipient_code: str
    reason: str


@dataclass(frozen=True)
class TransferResult:
    status: str  # normalized: pending | success | failed | reversed | unknown | not_found
    provider_reference: str = ""
    provider_transfer_code: str = ""
    fee_minor: int = 0
    failure_reason: str = ""
    raw: dict = field(default_factory=dict)


@dataclass(frozen=True)
class VerifiedPayment:
    reference: str
    status: str  # success | failed | pending
    amount_minor: int
    fee_minor: int = 0
    currency: str = "NGN"
    channel: str = ""
    customer_code: str = ""
    is_test: bool = True
    metadata: dict = field(default_factory=dict)
    paid_at: datetime | None = None
    raw: dict = field(default_factory=dict)


@dataclass(frozen=True)
class NormalizedPaymentEvent:
    kind: str  # salary_received | transfer_update | va_assigned | va_failed | ignored
    data: dict = field(default_factory=dict)


class PaymentProvider(Protocol):
    name: str

    def create_virtual_account(self, *, user, existing_customer_code: str = "") -> VirtualAccountResult: ...

    def pay_in(self, *, user, amount_minor: int, reference: str, metadata: dict) -> dict: ...

    def list_banks(self) -> list[dict]: ...

    def resolve_account(self, *, account_number: str, bank_code: str) -> dict: ...

    def create_recipient(self, *, name: str, account_number: str, bank_code: str, currency: str = "NGN") -> str: ...

    def transfer(self, req: TransferRequest) -> TransferResult: ...

    def verify_transfer(self, reference: str) -> TransferResult: ...

    def verify_payment(self, reference: str) -> VerifiedPayment: ...

    def list_transactions(self, *, since: datetime, until: datetime | None = None) -> list[dict]: ...

    def list_transfers(self, *, since: datetime, until: datetime | None = None) -> list[dict]: ...

    def verify_webhook(self, *, body: bytes, headers) -> bool: ...

    def parse_webhook(self, payload: dict) -> NormalizedPaymentEvent: ...
