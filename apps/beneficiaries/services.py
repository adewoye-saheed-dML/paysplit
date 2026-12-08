"""Beneficiary & bank-lookup services (FR-12, FR-13)."""
from django.core.cache import cache
from django.db import transaction

from apps.audit.services import audit
from apps.beneficiaries.models import Beneficiary
from apps.core.crypto import encrypt, mask
from apps.core.exceptions import DomainError
from apps.payments.ports import ProviderError
from apps.payments.router import payment_provider_for

BANKS_CACHE_KEY = "paysplit:banks:NG"
BANKS_CACHE_TTL = 60 * 60 * 24  # 24 hours


def list_supported_banks(user=None) -> list[dict]:
    cached = cache.get(BANKS_CACHE_KEY)
    if cached is not None:
        return cached
    provider = payment_provider_for(user)
    banks = provider.list_banks()
    cache.set(BANKS_CACHE_KEY, banks, BANKS_CACHE_TTL)
    return banks


def resolve_bank_account(*, user, account_number: str, bank_code: str) -> dict:
    provider = payment_provider_for(user)
    try:
        return provider.resolve_account(account_number=account_number, bank_code=bank_code)
    except ProviderError as exc:
        raise DomainError(
            f"Could not verify bank account details: {exc.message}",
            code="invalid_bank_account",
        ) from exc


def _resolve_bank_name(user, bank_code: str, fallback: str = "") -> str:
    try:
        for b in list_supported_banks(user):
            if b["code"] == bank_code:
                return b["name"]
    except Exception:  # noqa: BLE001
        pass
    return fallback or bank_code


def create_beneficiary(
    *,
    user,
    name: str,
    category: str,
    bank_code: str,
    account_number: str,
    bank_name: str = "",
    narration: str = "",
    request=None,
) -> Beneficiary:
    """Validate account server-side via provider and create payout recipient (no transfer initiated)."""
    provider = payment_provider_for(user)
    resolved = resolve_bank_account(user=user, account_number=account_number, bank_code=bank_code)
    account_name = resolved["account_name"] or name
    resolved_bank_name = bank_name.strip() or _resolve_bank_name(user, bank_code)

    try:
        recipient_code = provider.create_recipient(
            name=account_name,
            account_number=account_number,
            bank_code=bank_code,
        )
    except ProviderError as exc:
        raise DomainError(
            f"Could not register beneficiary with payment provider: {exc.message}",
            code="beneficiary_provider_rejected",
        ) from exc

    with transaction.atomic():
        beneficiary = Beneficiary.objects.create(
            user=user,
            name=name.strip(),
            category=category,
            bank_code=bank_code.strip(),
            bank_name=resolved_bank_name,
            account_number_encrypted=encrypt(account_number),
            account_number_last4=account_number[-4:],
            account_name=account_name,
            narration=narration.strip(),
            provider=provider.name,
            provider_recipient_code=recipient_code,
        )
        audit(
            "beneficiary.created",
            actor=user,
            target=beneficiary,
            metadata={"category": category, "bank": resolved_bank_name, "account_masked": mask(beneficiary.account_number_last4)},
            request=request,
        )
    return beneficiary


def update_beneficiary(*, beneficiary: Beneficiary, data: dict, request=None) -> Beneficiary:
    bank_changed = "bank_code" in data or "account_number" in data
    if bank_changed:
        new_bank_code = data.get("bank_code", beneficiary.bank_code)
        new_acct = data.get("account_number")
        if not new_acct:
            raise DomainError("Provide account_number when updating bank_code.", code="validation_error")
        provider = payment_provider_for(beneficiary.user)
        resolved = resolve_bank_account(user=beneficiary.user, account_number=new_acct, bank_code=new_bank_code)
        account_name = resolved["account_name"] or data.get("name", beneficiary.name)
        try:
            recipient_code = provider.create_recipient(
                name=account_name,
                account_number=new_acct,
                bank_code=new_bank_code,
            )
        except ProviderError as exc:
            raise DomainError(f"Could not revalidate beneficiary: {exc.message}", code="beneficiary_provider_rejected") from exc

        beneficiary.bank_code = new_bank_code
        beneficiary.bank_name = data.get("bank_name") or _resolve_bank_name(beneficiary.user, new_bank_code)
        beneficiary.account_number_encrypted = encrypt(new_acct)
        beneficiary.account_number_last4 = new_acct[-4:]
        beneficiary.account_name = account_name
        beneficiary.provider_recipient_code = recipient_code

    for field in ("name", "category", "narration"):
        if field in data:
            val = data[field]
            setattr(beneficiary, field, val.strip() if isinstance(val, str) else val)

    beneficiary.save()
    action = "beneficiary.bank_changed" if bank_changed else "beneficiary.updated"
    audit(
        action,
        actor=beneficiary.user,
        target=beneficiary,
        metadata={"bank_changed": bank_changed, "account_masked": mask(beneficiary.account_number_last4)},
        request=request,
    )
    return beneficiary


def archive_beneficiary(*, beneficiary: Beneficiary, request=None) -> None:
    """Soft-remove beneficiary, pause any linked split rule, preserve transfer history (FR-12)."""
    from apps.splits.models import SplitRule

    with transaction.atomic():
        beneficiary.is_archived = True
        beneficiary.save(update_fields=["is_archived", "updated_at"])
        SplitRule.objects.filter(beneficiary=beneficiary, is_deleted=False).update(status=SplitRule.Status.PAUSED)
        audit("beneficiary.archived", actor=beneficiary.user, target=beneficiary, request=request)
