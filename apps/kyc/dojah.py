"""Dojah Nigeria KYC adapter (BVN/NIN lookup + liveness + selfie verification)."""
import hashlib
import hmac
import logging

import requests
from django.conf import settings

from apps.core.exceptions import ProviderUnavailable
from apps.kyc.ports import IdentityResult, LivenessResult, NormalizedKycEvent

logger = logging.getLogger(__name__)


def _norm_name(val: str | None) -> str:
    return "".join(ch for ch in (val or "").strip().lower() if ch.isalpha())


def names_match(user_first: str, user_last: str, prov_first: str | None, prov_last: str | None) -> bool:
    uf, ul = _norm_name(user_first), _norm_name(user_last)
    pf, pl = _norm_name(prov_first), _norm_name(prov_last)
    if not pf and not pl:
        return False
    # Exact or swapped match (common in Nigerian BVN/NIN records)
    return (uf == pf and ul == pl) or (uf == pl and ul == pf) or (uf in (pf, pl) and ul in (pf, pl))


class DojahProvider:
    name = "dojah"

    def _headers(self) -> dict:
        return {
            "AppId": settings.DOJAH_APP_ID,
            "Authorization": settings.DOJAH_SECRET_KEY,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _request(self, method: str, path: str, *, params=None, json_body=None) -> tuple[int, dict]:
        url = f"{settings.DOJAH_BASE_URL.rstrip('/')}{path}"
        try:
            resp = requests.request(method, url, headers=self._headers(), params=params, json=json_body, timeout=(5, 25))
        except (requests.Timeout, requests.ConnectionError) as exc:
            logger.warning("dojah_network_error", extra={"path": path, "error": str(exc)})
            raise ProviderUnavailable("Verification provider is temporarily unreachable.") from exc
        if resp.status_code >= 500:
            logger.error("dojah_server_error", extra={"path": path, "status": resp.status_code})
            raise ProviderUnavailable("Verification provider returned a server error.")
        try:
            body = resp.json()
        except ValueError:
            body = {}
        return resp.status_code, body

    def verify_identity(self, *, id_type: str, id_number: str, user) -> IdentityResult:
        if id_type == "BVN":
            code, body = self._request("GET", "/api/v1/kyc/bvn/full", params={"bvn": id_number})
        elif id_type == "NIN":
            code, body = self._request("GET", "/api/v1/kyc/nin", params={"nin": id_number})
        else:
            return IdentityResult(passed=False, status="failed", reason="Unsupported ID type for Nigeria.")

        entity = body.get("entity") or {}
        if code != 200 or not entity:
            msg = body.get("error") or body.get("message") or "Identity could not be verified."
            return IdentityResult(passed=False, status="failed", reason=str(msg), redacted={"http_status": code})

        prov_first = entity.get("first_name") or entity.get("firstname")
        prov_last = entity.get("last_name") or entity.get("surname") or entity.get("lastname")
        matched = names_match(user.first_name, user.last_name, prov_first, prov_last)
        ref = str(entity.get("reference_id") or body.get("reference_id") or "")

        if not matched:
            return IdentityResult(
                passed=False,
                status="failed",
                provider_reference=ref,
                reason="Profile name does not match the identity record.",
                redacted={"http_status": code, "name_match": False},
            )

        return IdentityResult(
            passed=True,
            status="passed",
            provider_reference=ref,
            redacted={"http_status": code, "name_match": True},
        )

    def verify_liveness(self, *, selfie_b64: str, id_type: str, id_number: str, user) -> LivenessResult:
        # 1. Liveness check
        l_code, l_body = self._request("POST", "/api/v1/ml/liveness/", json_body={"image": selfie_b64})
        l_entity = l_body.get("entity") or {}
        liveness_block = l_entity.get("liveness") if isinstance(l_entity.get("liveness"), dict) else l_entity
        liveness_ok = l_code == 200 and bool(
            liveness_block.get("liveness_check")
            or liveness_block.get("is_live")
            or (liveness_block.get("liveness_probability", 0) >= 0.5)
        )
        if not liveness_ok:
            return LivenessResult(
                passed=False,
                status="failed",
                reason="Liveness check did not pass. Please ensure good lighting and retry.",
                redacted={"liveness_http_status": l_code, "liveness_passed": False},
            )

        # 2. Selfie match against BVN or NIN photo
        if id_type == "BVN":
            m_code, m_body = self._request(
                "POST", "/api/v1/kyc/bvn/verify", json_body={"bvn": id_number, "selfie_image": selfie_b64}
            )
        else:
            m_code, m_body = self._request(
                "POST", "/api/v1/kyc/nin/verify", json_body={"nin": id_number, "selfie_image": selfie_b64}
            )

        m_entity = m_body.get("entity") or {}
        sv = m_entity.get("selfie_verification") or {}
        match_ok = m_code == 200 and bool(sv.get("match") or m_entity.get("match"))
        ref = str(m_body.get("reference_id") or l_body.get("reference_id") or "")

        if m_entity.get("status") == "pending":
            return LivenessResult(
                passed=False,
                status="pending_review",
                provider_reference=ref,
                reason="Verification is pending manual review.",
                redacted={"liveness_passed": True, "selfie_match": "pending_review"},
            )

        if not match_ok:
            return LivenessResult(
                passed=False,
                status="failed",
                provider_reference=ref,
                reason="Selfie did not match the identity document photo.",
                redacted={"liveness_passed": True, "selfie_match": False, "match_http_status": m_code},
            )

        return LivenessResult(
            passed=True,
            status="passed",
            provider_reference=ref,
            redacted={"liveness_passed": True, "selfie_match": True},
        )

    def get_status(self, *, reference: str) -> str:
        code, body = self._request("GET", "/api/v1/kyc/verification", params={"reference_id": reference})
        if code != 200:
            return "pending_review"
        raw = str((body.get("entity") or {}).get("status") or "").lower()
        return self._map_status(raw)

    def verify_webhook(self, *, body: bytes, headers) -> bool:
        sig = headers.get("x-dojah-signature", "")
        if not sig or not settings.DOJAH_SECRET_KEY:
            return False
        calc = hmac.new(settings.DOJAH_SECRET_KEY.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, calc)

    def handle_webhook(self, payload: dict) -> NormalizedKycEvent:
        raw_status = str(payload.get("verification_status") or payload.get("status") or "").lower()
        return NormalizedKycEvent(
            provider_reference=str(payload.get("reference_id") or ""),
            status=self._map_status(raw_status),
            reason=str(payload.get("message") or ""),
            user_email=str((payload.get("data") or {}).get("email") or payload.get("email") or ""),
        )

    @staticmethod
    def _map_status(raw: str) -> str:
        mapping = {
            "completed": "approved",
            "approved": "approved",
            "success": "approved",
            "passed": "approved",
            "failed": "rejected",
            "rejected": "rejected",
            "pending": "pending_review",
            "in_review": "pending_review",
        }
        return mapping.get(raw, "action_required")
