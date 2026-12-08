"""Reconciliation against provider record of truth + internal ledger invariants (Scope §5)."""
import logging
from datetime import timedelta

from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.ledger.models import LedgerAccount
from apps.ledger.services import get_balance, get_system_account, global_balance_check
from apps.payments.models import ReconciliationIssue, SalaryPayment, Transfer
from apps.payments.ports import ProviderError, ProviderTimeout, TransferResult
from apps.payments.router import payment_provider_for
from apps.payments.services import apply_transfer_result, ingest_salary
from apps.core.exceptions import ProviderUnavailable

logger = logging.getLogger(__name__)


def _record_issue(kind: str, reference: str, details: dict) -> ReconciliationIssue:
    issue, _ = ReconciliationIssue.objects.update_or_create(
        kind=kind,
        reference=reference,
        defaults={"details": details, "resolved_at": None},
    )
    return issue


def reconcile_ledger_invariants() -> list[ReconciliationIssue]:
    issues = []
    if not global_balance_check():
        issues.append(
            _record_issue(
                ReconciliationIssue.Kind.LEDGER_IMBALANCE,
                f"global:{timezone.now().date().isoformat()}",
                {"message": "Global SUM(debits) != SUM(credits)."},
            )
        )

    for acct in LedgerAccount.objects.filter(kind=LedgerAccount.Kind.LIABILITY).exclude(code="TRANSFERS_IN_FLIGHT"):
        bal = get_balance(acct)
        if bal < 0:
            issues.append(
                _record_issue(
                    ReconciliationIssue.Kind.NEGATIVE_BALANCE,
                    acct.code,
                    {"balance_minor": bal},
                )
            )

    in_flight_acct = get_system_account("TRANSFERS_IN_FLIGHT")
    in_flight_ledger = get_balance(in_flight_acct)
    active_transfers = Transfer.objects.filter(
        status__in=[
            Transfer.Status.QUEUED,
            Transfer.Status.PENDING,
            Transfer.Status.RETRYING,
            Transfer.Status.UNKNOWN,
        ]
    ).aggregate(total=Coalesce(Sum("amount_minor"), 0))["total"]
    if in_flight_ledger != int(active_transfers):
        issues.append(
            _record_issue(
                ReconciliationIssue.Kind.IN_FLIGHT_MISMATCH,
                f"in_flight:{timezone.now().date().isoformat()}",
                {"ledger_minor": in_flight_ledger, "active_transfers_minor": int(active_transfers)},
            )
        )
    return issues


def reconcile_with_provider(*, days: int = 2, provider=None) -> dict:
    """Compare Paystack transactions & transfers against local DB; surface mismatches and heal missed pay-ins."""
    provider = provider or payment_provider_for()
    since = timezone.now() - timedelta(days=days)
    summary = {"healed_payins": 0, "updated_transfers": 0, "issues_found": 0}

    # 1. Incoming salary payments
    try:
        txns = provider.list_transactions(since=since)
    except (ProviderTimeout, ProviderUnavailable, ProviderError) as exc:
        logger.warning("recon_list_transactions_failed", extra={"error": str(exc)})
        txns = []

    for row in txns:
        ref = str(row.get("reference") or "")
        channel = str(row.get("channel") or "")
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        if not ref or (channel != "dedicated_nuban" and meta.get("kind") != "salary_payin"):
            continue
        local = SalaryPayment.objects.filter(provider_reference=ref).first()
        if not local:
            sp = ingest_salary(
                {
                    "reference": ref,
                    "channel": channel,
                    "customer_code": str((row.get("customer") or {}).get("customer_code") or ""),
                    "metadata": meta,
                    "source": "admin_payin" if meta.get("kind") == "salary_payin" else "dva",
                },
                provider=provider,
            )
            if sp:
                summary["healed_payins"] += 1
                _record_issue(
                    ReconciliationIssue.Kind.MISSING_LOCALLY,
                    ref,
                    {"type": "salary_payment", "amount_minor": sp.amount_minor, "auto_healed": True},
                )
                summary["issues_found"] += 1
        elif int(row.get("amount") or 0) != local.amount_minor:
            _record_issue(
                ReconciliationIssue.Kind.AMOUNT_MISMATCH,
                ref,
                {"local_minor": local.amount_minor, "provider_minor": int(row.get("amount") or 0)},
            )
            summary["issues_found"] += 1

    # 2. Outbound transfers
    try:
        transfers = provider.list_transfers(since=since)
    except (ProviderTimeout, ProviderUnavailable, ProviderError) as exc:
        logger.warning("recon_list_transfers_failed", extra={"error": str(exc)})
        transfers = []

    for row in transfers:
        ref = str(row.get("reference") or "")
        if not ref:
            continue
        local = Transfer.objects.filter(reference=ref).first()
        if not local:
            continue
        res = provider._to_transfer_result(row)
        if local.status in (Transfer.Status.PENDING, Transfer.Status.UNKNOWN, Transfer.Status.RETRYING):
            if res.status != local.status:
                apply_transfer_result(local.id, res)
                summary["updated_transfers"] += 1
        elif local.status != res.status:
            # Finalized mismatch — surface for operator review, do not silently overwrite
            _record_issue(
                ReconciliationIssue.Kind.STATUS_MISMATCH,
                ref,
                {"local_status": local.status, "provider_status": res.status},
            )
            summary["issues_found"] += 1

    # 3. Ledger invariants
    ledger_issues = reconcile_ledger_invariants()
    summary["issues_found"] += len(ledger_issues)
    return summary
