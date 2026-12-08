"""Wallet services including safe archival and Wallet -> Salary Account movement (FR-09, FR-11)."""
from django.db import transaction

from apps.audit.services import audit
from apps.core.eligibility import require_financial_eligibility
from apps.core.exceptions import Conflict, InsufficientFunds
from apps.core.refs import generate_reference
from apps.ledger.models import LedgerAccount
from apps.ledger.services import (
    get_balance,
    get_or_create_salary_ledger_account,
    get_or_create_wallet_ledger_account,
    get_wallet_balance,
    post_journal,
)
from apps.wallets.models import Wallet


def create_wallet(*, user, name: str, category: str, target_amount_minor=None, description: str = "", request=None) -> Wallet:
    with transaction.atomic():
        wallet = Wallet.objects.create(
            user=user,
            name=name.strip(),
            category=category,
            target_amount_minor=target_amount_minor,
            description=description.strip(),
        )
        get_or_create_wallet_ledger_account(wallet)
        audit(
            "wallet.created",
            actor=user,
            target=wallet,
            metadata={"name": wallet.name, "category": wallet.category, "target_amount_minor": target_amount_minor},
            request=request,
        )
    return wallet


def archive_wallet(*, wallet: Wallet, request=None) -> None:
    """Archive a wallet only if zero balance and no pending transactions (FR-09)."""
    from apps.splits.models import SplitRule
    from apps.transactions.models import FinancialTransaction

    bal = get_wallet_balance(wallet)
    if bal != 0:
        raise Conflict(
            "Cannot delete a wallet with a non-zero balance. Move funds back to your salary account first.",
            code="wallet_not_empty",
            details={"balance_minor": bal},
        )
    if FinancialTransaction.objects.filter(wallet=wallet, status__in=["pending", "retrying"]).exists():
        raise Conflict(
            "Cannot delete a wallet while transactions are pending.",
            code="wallet_pending_transactions",
        )

    with transaction.atomic():
        wallet.is_archived = True
        wallet.save(update_fields=["is_archived", "updated_at"])
        # Pause any active rule targeting this wallet without redirecting it (PRD 9.3)
        SplitRule.objects.filter(wallet=wallet, is_deleted=False).update(status=SplitRule.Status.PAUSED)
        audit("wallet.archived", actor=wallet.user, target=wallet, request=request)


def preview_move_to_salary(*, wallet: Wallet, amount_minor: int) -> dict:
    require_financial_eligibility(wallet.user)
    if amount_minor <= 0:
        raise Conflict("Amount must be positive.", code="invalid_amount")

    from apps.transactions.models import FinancialTransaction

    if FinancialTransaction.objects.filter(wallet=wallet, status__in=["pending", "retrying"]).exists():
        raise Conflict("Cannot move funds while wallet has pending transactions.", code="wallet_pending_transactions")

    avail = get_wallet_balance(wallet)
    if amount_minor > avail:
        raise InsufficientFunds(
            "Requested amount exceeds available wallet balance.",
            details={"requested_minor": amount_minor, "available_minor": avail},
        )
    sa = wallet.user.salary_account
    return {
        "source_wallet": {"id": str(wallet.id), "name": wallet.name, "available_balance_minor": avail},
        "destination_salary_account": {
            "bank_name": sa.bank_name,
            "account_number": sa.account_number,
            "account_name": sa.account_name,
        },
        "amount_minor": amount_minor,
        "fee_minor": 0,
        "currency": wallet.currency,
        "movement_type": "internal_wallet_to_salary",
    }


def move_wallet_to_salary(*, wallet: Wallet, amount_minor: int, idempotency_key: str, request=None) -> dict:
    """Internal movement from a Wallet back to the user's Salary Account (FR-11)."""
    from apps.transactions.models import FinancialTransaction

    require_financial_eligibility(wallet.user)
    if amount_minor <= 0:
        raise Conflict("Amount must be positive.", code="invalid_amount")

    with transaction.atomic():
        wallet_acct = LedgerAccount.objects.select_for_update().get(wallet=wallet)
        salary_acct = get_or_create_salary_ledger_account(wallet.user)

        if FinancialTransaction.objects.filter(wallet=wallet, status__in=["pending", "retrying"]).exists():
            raise Conflict("Cannot move funds while wallet has pending transactions.", code="wallet_pending_transactions")

        avail = get_balance(wallet_acct)
        if amount_minor > avail:
            raise InsufficientFunds(
                "Requested amount exceeds available wallet balance.",
                details={"requested_minor": amount_minor, "available_minor": avail},
            )

        txn = FinancialTransaction.objects.create(
            reference=generate_reference("W2S"),
            user=wallet.user,
            type=FinancialTransaction.Type.WALLET_TO_SALARY,
            status=FinancialTransaction.Status.SUCCESS,
            amount_minor=amount_minor,
            fee_minor=0,
            currency=wallet.currency,
            description=f"Moved from {wallet.name} wallet to salary account",
            source_label=f"Wallet: {wallet.name}",
            destination_label="Salary Collection Account",
            wallet=wallet,
        )
        post_journal(
            reference=f"w2s:{wallet.user_id}:{idempotency_key}",
            kind="wallet_to_salary",
            lines=[(wallet_acct, amount_minor, 0), (salary_acct, 0, amount_minor)],
            financial_transaction=txn,
            memo=f"Wallet {wallet.name} -> Salary Account",
        )
        audit(
            "wallet.move_to_salary",
            actor=wallet.user,
            target=wallet,
            metadata={"amount_minor": amount_minor, "transaction_reference": txn.reference},
            request=request,
        )
        new_wallet_bal = get_balance(wallet_acct)
        new_salary_bal = get_balance(salary_acct)

    return {
        "transaction_reference": txn.reference,
        "status": txn.status,
        "amount_minor": amount_minor,
        "fee_minor": 0,
        "currency": wallet.currency,
        "source_wallet_id": str(wallet.id),
        "wallet_balance_minor": new_wallet_bal,
        "salary_account_balance_minor": new_salary_bal,
    }
