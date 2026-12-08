"""Double-entry ledger posting and balance derivation services (FR-27).

Balances are ALWAYS derived from JournalLine sums — never mutated in place.
"""
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.db.models.functions import Coalesce

from apps.ledger.models import JournalEntry, JournalLine, LedgerAccount


class LedgerImbalanceError(ValueError):
    """Raised when a journal entry's debits do not equal its credits or are invalid."""


SYSTEM_ACCOUNTS = {
    "PAYSTACK_CASH": LedgerAccount.Kind.ASSET,
    "TRANSFERS_IN_FLIGHT": LedgerAccount.Kind.LIABILITY,
    "PROVIDER_FEES": LedgerAccount.Kind.EXPENSE,
}


def get_system_account(code: str, currency: str = settings.CURRENCY) -> LedgerAccount:
    if code not in SYSTEM_ACCOUNTS:
        raise ValueError(f"Unknown system ledger account: {code}")
    account, _ = LedgerAccount.objects.get_or_create(
        code=code,
        defaults={"kind": SYSTEM_ACCOUNTS[code], "currency": currency},
    )
    return account


def get_or_create_salary_ledger_account(user) -> LedgerAccount:
    account, _ = LedgerAccount.objects.get_or_create(
        code=f"USER_SALARY:{user.id}",
        defaults={"kind": LedgerAccount.Kind.LIABILITY, "user": user, "currency": settings.CURRENCY},
    )
    return account


def get_or_create_wallet_ledger_account(wallet) -> LedgerAccount:
    account, _ = LedgerAccount.objects.get_or_create(
        code=f"USER_WALLET:{wallet.id}",
        defaults={
            "kind": LedgerAccount.Kind.LIABILITY,
            "user": wallet.user,
            "wallet": wallet,
            "currency": wallet.currency,
        },
    )
    return account


@transaction.atomic
def post_journal(
    *,
    reference: str,
    kind: str,
    lines: list[tuple[LedgerAccount, int, int]],
    financial_transaction=None,
    memo: str = "",
) -> JournalEntry:
    """Create a balanced, immutable journal entry idempotently by `reference`.

    `lines` is a list of `(LedgerAccount, debit_minor, credit_minor)` tuples.
    """
    if not lines or len(lines) < 2:
        raise LedgerImbalanceError("A journal entry requires at least two lines.")

    debits = 0
    credits = 0
    currencies = set()
    for acct, d, c in lines:
        if not isinstance(d, int) or not isinstance(c, int):
            raise LedgerImbalanceError("Ledger amounts must be integer minor units.")
        if (d <= 0 and c <= 0) or (d > 0 and c > 0) or d < 0 or c < 0:
            raise LedgerImbalanceError("Each journal line must have exactly one positive side (debit or credit).")
        debits += d
        credits += c
        currencies.add(acct.currency)

    if len(currencies) != 1:
        raise LedgerImbalanceError(f"Mixed currencies in a single journal entry: {currencies}")
    if debits != credits or debits <= 0:
        raise LedgerImbalanceError(f"Unbalanced journal entry ({reference}): debits={debits} != credits={credits}")

    existing = JournalEntry.objects.filter(reference=reference).first()
    if existing:
        return existing

    try:
        with transaction.atomic():
            entry = JournalEntry.objects.create(
                reference=reference,
                kind=kind,
                financial_transaction=financial_transaction,
                memo=memo[:255],
            )
            JournalLine.objects.bulk_create(
                [
                    JournalLine(entry=entry, account=acct, debit_minor=d, credit_minor=c)
                    for acct, d, c in lines
                ]
            )
            return entry
    except IntegrityError:
        return JournalEntry.objects.get(reference=reference)


def get_balance(account: LedgerAccount, *, before=None, up_to=None) -> int:
    """Derive balance from authoritative JournalLine rows."""
    qs = account.lines.all()
    if before is not None:
        qs = qs.filter(created_at__lt=before)
    if up_to is not None:
        qs = qs.filter(created_at__lte=up_to)
    agg = qs.aggregate(
        d=Coalesce(Sum("debit_minor"), 0),
        c=Coalesce(Sum("credit_minor"), 0),
    )
    if account.kind == LedgerAccount.Kind.LIABILITY:
        return int(agg["c"] - agg["d"])
    return int(agg["d"] - agg["c"])


def get_user_salary_balance(user) -> int:
    acct = LedgerAccount.objects.filter(code=f"USER_SALARY:{user.id}").first()
    return get_balance(acct) if acct else 0


def get_wallet_balance(wallet) -> int:
    acct = LedgerAccount.objects.filter(wallet=wallet).first()
    return get_balance(acct) if acct else 0


def get_wallet_totals(wallet) -> dict:
    acct = LedgerAccount.objects.filter(wallet=wallet).first()
    if not acct:
        return {"balance_minor": 0, "total_allocated_minor": 0, "total_moved_to_salary_minor": 0}
    alloc = acct.lines.filter(entry__kind="wallet_allocation").aggregate(s=Coalesce(Sum("credit_minor"), 0))["s"]
    moved = acct.lines.filter(entry__kind="wallet_to_salary").aggregate(s=Coalesce(Sum("debit_minor"), 0))["s"]
    return {
        "balance_minor": get_balance(acct),
        "total_allocated_minor": int(alloc),
        "total_moved_to_salary_minor": int(moved),
    }


def global_balance_check() -> bool:
    """Verify global double-entry accounting invariant: SUM(debits) == SUM(credits)."""
    agg = JournalLine.objects.aggregate(
        d=Coalesce(Sum("debit_minor"), 0),
        c=Coalesce(Sum("credit_minor"), 0),
    )
    return int(agg["d"]) == int(agg["c"])
