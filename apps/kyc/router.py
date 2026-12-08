"""Regional KYC router & jurisdiction configuration (Scope Appendix B, FR-04)."""
from apps.core.exceptions import DomainError
from apps.kyc.dojah import DojahProvider
from apps.kyc.ports import VerificationProvider


class UnsupportedRegionError(DomainError):
    status_code = 422
    default_code = "unsupported_region"
    default_detail = "Identity verification is not yet enabled for your selected country."


REGIONAL_KYC_CONFIG = {
    "NG": {
        "country": "NG",
        "supported": True,
        "provider": "dojah",
        "identity_options": ["BVN", "NIN"],
        "requires_both": False,
        "liveness_required": True,
        "fields": {
            "BVN": [{"name": "id_number", "label": "Bank Verification Number (BVN)", "pattern": "^\\d{11}$", "required": True}],
            "NIN": [{"name": "id_number", "label": "National Identification Number (NIN)", "pattern": "^\\d{11}$", "required": True}],
        },
    },
}


def get_kyc_config_for_country(country: str) -> dict:
    code = (country or "").upper()
    if code in REGIONAL_KYC_CONFIG:
        return REGIONAL_KYC_CONFIG[code]
    return {
        "country": code,
        "supported": False,
        "provider": None,
        "identity_options": [],
        "liveness_required": True,
        "message": "International KYC adapters plug into VerificationProvider; Nigeria (NG) is active for v1 launch.",
    }


def verification_provider_for(user) -> VerificationProvider:
    country = (user.country or "").upper()
    if country == "NG":
        return DojahProvider()
    raise UnsupportedRegionError(
        f"Identity verification for country '{country or 'unset'}' is not enabled. Set country to NG in profile setup."
    )
