"""Provider-agnostic verification port (Scope Appendix B)."""
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class IdentityResult:
    passed: bool
    status: str  # passed | failed | pending_review
    provider_reference: str = ""
    reason: str = ""
    redacted: dict = field(default_factory=dict)


@dataclass(frozen=True)
class LivenessResult:
    passed: bool
    status: str  # passed | failed | pending_review
    provider_reference: str = ""
    reason: str = ""
    redacted: dict = field(default_factory=dict)


@dataclass(frozen=True)
class NormalizedKycEvent:
    provider_reference: str
    status: str  # approved | rejected | pending_review | action_required
    reason: str = ""
    user_email: str = ""


class VerificationProvider(Protocol):
    name: str

    def verify_identity(self, *, id_type: str, id_number: str, user) -> IdentityResult: ...

    def verify_liveness(self, *, selfie_b64: str, id_type: str, id_number: str, user) -> LivenessResult: ...

    def get_status(self, *, reference: str) -> str: ...

    def verify_webhook(self, *, body: bytes, headers) -> bool: ...

    def handle_webhook(self, payload: dict) -> NormalizedKycEvent: ...
