"""Payment orchestration: DVA provisioning, salary ingestion, transfers, retries, and callbacks."""
import logging
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.services import current_pay_cycle
from apps.audit.services import audit
from apps.core.crypto import mask
from apps.core.eligibility import require_financial_eligibility, require_kyc_approved
from apps.core.exceptions import LimitExceeded, ProviderUnavailable
from apps.core.money import format_minor
from apps.core.refs import generate_reference
from apps.ledger.services import get_or_create_salary_ledger_account, get_system_account, post_journal
from apps.notifications.services import notify
from apps.payments.models import SalaryAccount, SalaryPayment, Transfer
from apps.payments.ports import (
    NormalizedPaymentEvent,
    ProviderError,
    ProviderTimeout,
    TransferRequest,
    TransferResult,
)
from apps.payments.router import payment_provider_for

logger = logging.getLogger(__name__)

# Monotonic transfer state machine: finalized statuses never regress (PRD 11.2)
ALLOWED_TRANSFER_TRANSITIONS = {
    Transfer.Status.QUEUED: {
        Transfer.Status.PENDING,
        Transfer.Status.RETRYING,
        Transfer.Status.UNKNOWN,
        Transfer.Status.FAILED,
        Transfer.Status.SUCCESS,
    },
    Transfer.Status.RETRYING: {
        Transfer.Status.PENDING,
        Transfer.Status.UNKNOWN,
        Transfer.Status.FAILED,
        Transfer.Status.SUCCESS,
    },
    Transfer.Status.UNKNOWN: {
        Transfer.Status.PENDING,
        Transfer.Status.RETRYING,
        Transfer.Status.FAILED,
        Transfer.Status.SUCCESS,
    },
    Transfer.Status.PENDING: {
        Transfer.Status.SUCCESS,
        Transfer.Status.FAILED,
        Transfer.Status.REVERSED,
        Transfer.Status.UNKNOWN,
    },
    Transfer.Status.SUCCESS: {Transfer.Status.REVERSED},
    Transfer.Status.FAILED: set(),
    Transfer.Status.REVERSED: set(),
}

RETRY_BACKOFF_MINUTES = [1, 5, 15, 30, 60]
MAX_TRANSFER_ATTEMPTS = 5


def provision_salary_account(user: User, *, request=None) -> SalaryAccount:
    """Provision a dedicated virtual collection account for an eligible user (FR-07)."""
    require_kyc_approved(user)
    provider = payment_provider_for(user)
    ledger_acct = get_or_create_salary_ledger_account(user)

    sa, _ = SalaryAccount.objects.get_or_create(
        user=user,
        defaults={
            "provider": provider.name,
            "status": SalaryAccount.Status.PENDING,
            "ledger_account": ledger_acct,
        },
    )
    if sa.status == SalaryAccount.Status.ACTIVE and sa.account_number:
        return sa

    res = provider.create_virtual_account(user=user, existing_customer_code=sa.provider_customer_code)

    with transaction.atomic():
        sa = SalaryAccount.objects.select_for_update().get(pk=sa.pk)
        sa.provider = provider.name
        if res.provider_customer_code:
            sa.provider_customer_code = res.provider_customer_code
        if res.provider_account_id:
            sa.provider_account_id = res.provider_account_id
        sa.account_number = res.account_number or sa.account_number
        sa.account_name = res.account_name or sa.account_name
        sa.bank_name = res.bank_name or sa.bank_name
        sa.status = res.status
        sa.failure_reason = res.failure_reason
        sa.save()

        audit(
            "salary_account.provisioned",
            actor=user,
            target=sa,
            metadata={"status": sa.status, "bank": sa.bank_name},
            request=request,
        )
        if sa.status == SalaryAccount.Status.ACTIVE:
            notify(
                user=user,
                notif_type="salary_account_ready",
                title="Your salary account is ready",
                body=f"{sa.bank_name} — {sa.account_number} ({sa.account_name})",
                dedupe_key=f"sa_ready:{user.id}:{sa.account_number}",
                email_template="salary_account_ready",
                email_subject="Your dedicated PaySplit salary account is ready",
                email_context={
                    "first_name": user.first_name,
                    "bank_name": sa.bank_name,
                    "account_name": sa.account_name,
                    "account_number": sa.account_number,
                },
                mandatory=True,
            )
    return sa


def provision_salary_account_safe(user_id) -> None:
    """Best-effort hook invoked after KYC approval."""
    user = User.objects.filter(id=user_id).first()
    if not user:
        return
    try:
        provision_salary_account(user)
    except Exception:  # noqa: BLE001
        logger.exception("salary_account_auto_provision_failed", extra={"user_id": str(user_id)})


def _resolve_salary_user(event_data: dict, verified) -> User | None:
    meta = {**(event_data.get("metadata") or {}), **(verified.metadata or {})}
    user_id = meta.get("user_id")
    if user_id:
        user = User.objects.filter(id=user_id).first()
        if user:
            return user
    cust_code = verified.customer_code or event_data.get("customer_code")
    if cust_code:
        sa = SalaryAccount.objects.select_related("user").filter(provider_customer_code=cust_code).first()
        if sa:
            return sa.user
    return None


def ingest_salary(event_data: dict, *, provider=None) -> SalaryPayment | None:
    """Confirm salary with provider, record ledger + transaction idempotently, trigger auto-split (FR-07, FR-28)."""
    from apps.adminpanel.models import AdminPayinRun
    from apps.splits.services import auto_split_for_payment
    from apps.transactions.models import FinancialTransaction

    ref = event_data.get("reference")
    if not ref:
        return None

    existing = SalaryPayment.objects.filter(provider_reference=ref).first()
    if existing:
        return existing

    provider = provider or payment_provider_for()
    verified = provider.verify_payment(ref)
    if verified.status != "success" or verified.amount_minor <= 0:
        logger.info("salary_not_confirmed", extra={"reference": ref, "status": verified.status})
        return None

    user = _resolve_salary_user(event_data, verified)
    if not user:
        logger.warning("salary_payment_user_not_found", extra={"reference": ref})
        return None

    meta = {**(event_data.get("metadata") or {}), **(verified.metadata or {})}
    admin_run_id = meta.get("admin_run_id")
    source = (
        SalaryPayment.Source.ADMIN_PAYIN
        if (event_data.get("source") == "admin_payin" or meta.get("kind") == "salary_payin")
        else SalaryPayment.Source.DVA
    )
    received_at = verified.paid_at or timezone.now()
    pay_cycle = current_pay_cycle(user, received_at)

    with transaction.atomic():
        try:
            with transaction.atomic():
                txn = FinancialTransaction.objects.create(
                    reference=generate_reference("SAL"),
                    user=user,
                    type=FinancialTransaction.Type.SALARY_RECEIVED,
                    status=FinancialTransaction.Status.SUCCESS,
                    amount_minor=verified.amount_minor,
                    fee_minor=verified.fee_minor,
                    currency=verified.currency,
                    description="Salary received into dedicated collection account",
                    source_label="Employer / Pay-in",
                    destination_label="Salary Collection Account",
                    provider_reference=ref,
                )
                sp = SalaryPayment.objects.create(
                    user=user,
                    provider=provider.name,
                    provider_reference=ref,
                    amount_minor=verified.amount_minor,
                    fee_minor=verified.fee_minor,
                    currency=verified.currency,
                    status=SalaryPayment.Status.CONFIRMED,
                    pay_cycle=pay_cycle,
                    is_test=verified.is_test,
                    source=source,
                    financial_transaction=txn,
                    received_at=received_at,
                )
                txn.salary_payment = sp
                txn.save(update_fields=["salary_payment"])
        except IntegrityError:
            return SalaryPayment.objects.get(provider_reference=ref)

        # Double-entry ledger posting: debit PAYSTACK_CASH (+ PROVIDER_FEES if fee > 0), credit USER_SALARY
        cash = get_system_account("PAYSTACK_CASH", sp.currency)
        user_salary = get_or_create_salary_ledger_account(user)
        lines = []
        net_cash = sp.amount_minor - sp.fee_minor
        if net_cash > 0:
            lines.append((cash, net_cash, 0))
        if sp.fee_minor > 0:
            fees = get_system_account("PROVIDER_FEES", sp.currency)
            lines.append((fees, sp.fee_minor, 0))
        lines.append((user_salary, 0, sp.amount_minor))

        post_journal(
            reference=f"salary:{ref}",
            kind="salary_received",
            lines=lines,
            financial_transaction=txn,
            memo=f"Salary confirmed ({ref})",
        )

        # Link admin pay-in run if applicable (FR-32)
        if admin_run_id:
            AdminPayinRun.objects.filter(id=admin_run_id).update(
                status=AdminPayinRun.Status.CONFIRMED,
                salary_payment=sp,
                provider_reference=ref,
            )

        audit(
            "salary.received",
            actor=user,
            target=sp,
            metadata={"amount_minor": sp.amount_minor, "pay_cycle": pay_cycle, "source": source, "is_test": sp.is_test},
        )
        notify(
            user=user,
            notif_type="salary_received",
            title="Salary received",
            body=f"{format_minor(sp.amount_minor, sp.currency)} has been confirmed in your salary account.",
            dedupe_key=f"salary_received:{ref}",
            data={"salary_payment_id": str(sp.id), "transaction_reference": txn.reference},
            email_template="salary_received",
            email_subject="Salary received in your PaySplit account",
            email_context={
                "first_name": user.first_name,
                "amount_formatted": format_minor(sp.amount_minor, sp.currency),
                "reference": txn.reference,
            },
            mandatory=False,
        )

        sp_id = sp.id
        is_admin = bool(admin_run_id)
        transaction.on_commit(lambda: auto_split_for_payment(sp_id, is_admin_payin=is_admin))

    return sp


def _transition_transfer(t: Transfer, new_status: str) -> bool:
    if new_status == t.status:
        return False
    allowed = ALLOWED_TRANSFER_TRANSITIONS.get(t.status, set())
    if new_status not in allowed:
        logger.warning(
            "transfer_invalid_transition_ignored",
            extra={"reference": t.reference, "from": t.status, "to": new_status},
        )
        return False
    t.status = new_status
    return True


def _schedule_retry(transfer_id, error_msg: str) -> None:
    with transaction.atomic():
        t = Transfer.objects.select_for_update().get(id=transfer_id)
        if t.attempts >= MAX_TRANSFER_ATTEMPTS:
            # Exhausted retries -> fail & release reserved funds
            pass
        else:
            if not _transition_transfer(t, Transfer.Status.RETRYING):
                return
            backoff = RETRY_BACKOFF_MINUTES[min(t.attempts - 1, len(RETRY_BACKOFF_MINUTES) - 1)]
            t.last_error = error_msg[:255]
            t.next_attempt_at = timezone.now() + timedelta(minutes=backoff)
            t.save(update_fields=["status", "last_error", "next_attempt_at", "updated_at"])
            t.financial_transaction.status = "retrying"
            t.financial_transaction.failure_reason = t.last_error
            t.financial_transaction.save(update_fields=["status", "failure_reason", "updated_at"])
            notify(
                user=t.user,
                notif_type="transfer_retrying",
                title="Beneficiary transfer retrying",
                body=f"Transfer to {t.beneficiary.name} is temporarily delayed and will be retried.",
                dedupe_key=f"transfer_retrying:{t.reference}:{t.attempts}",
                data={"transaction_reference": t.financial_transaction.reference},
                mandatory=True,
            )
            return

    apply_transfer_result(
        transfer_id,
        TransferResult(status="failed", failure_reason=f"Exceeded max retries: {error_msg}"),
    )


def apply_transfer_result(transfer_id, res: TransferResult) -> Transfer:
    """Apply provider transfer state monotonically, settle/release ledger, and update execution (FR-28)."""
    from apps.splits.services import sync_execution_from_transfer
    from apps.transactions.models import FinancialTransaction

    with transaction.atomic():
        t = Transfer.objects.select_for_update().select_related("user", "beneficiary", "financial_transaction").get(
            id=transfer_id
        )
        if res.provider_transfer_code and not t.provider_transfer_code:
            t.provider_transfer_code = res.provider_transfer_code
        if res.provider_reference and not t.provider_reference:
            t.provider_reference = res.provider_reference
        if res.fee_minor:
            t.fee_minor = res.fee_minor

        changed = _transition_transfer(t, res.status)
        if not changed:
            t.save(update_fields=["provider_transfer_code", "provider_reference", "updated_at"])
            return t

        txn = t.financial_transaction
        txn.provider_reference = t.provider_transfer_code or t.provider_reference or txn.provider_reference
        txn.fee_minor = t.fee_minor

        in_flight = get_system_account("TRANSFERS_IN_FLIGHT", t.currency)
        cash = get_system_account("PAYSTACK_CASH", t.currency)

        if res.status == Transfer.Status.SUCCESS:
            t.finalized_at = timezone.now()
            t.last_error = ""
            post_journal(
                reference=f"settle:{t.reference}",
                kind="transfer_settle",
                lines=[(in_flight, t.amount_minor, 0), (cash, 0, t.amount_minor)],
                financial_transaction=txn,
                memo=f"Beneficiary transfer settled ({t.reference})",
            )
            if t.fee_minor > 0:
                fees = get_system_account("PROVIDER_FEES", t.currency)
                post_journal(
                    reference=f"transfer_fee:{t.reference}",
                    kind="fee",
                    lines=[(fees, t.fee_minor, 0), (cash, 0, t.fee_minor)],
                    financial_transaction=txn,
                    memo=f"Provider transfer fee ({t.reference})",
                )
            txn.status = FinancialTransaction.Status.SUCCESS
            txn.failure_reason = ""
            dest_label = f"{t.beneficiary.name} ({t.beneficiary.bank_name} {mask(t.beneficiary.account_number_last4)})"
            notify(
                user=t.user,
                notif_type="disbursement_receipt",
                title="Transfer completed",
                body=f"{format_minor(t.amount_minor, t.currency)} sent to {t.beneficiary.name}.",
                dedupe_key=f"transfer_success:{t.reference}",
                data={"transaction_reference": txn.reference},
                email_template="disbursement_receipt",
                email_subject=f"Disbursement Receipt — {format_minor(t.amount_minor, t.currency)}",
                email_context={
                    "first_name": t.user.first_name,
                    "reference": txn.reference,
                    "destination": dest_label,
                    "amount_formatted": format_minor(t.amount_minor, t.currency),
                    "date": t.finalized_at.strftime("%Y-%m-%d %H:%M UTC"),
                },
                mandatory=True,
            )

        elif res.status in (Transfer.Status.FAILED, Transfer.Status.REVERSED):
            t.finalized_at = timezone.now()
            t.last_error = (res.failure_reason or f"Transfer {res.status}")[:255]
            user_salary = get_or_create_salary_ledger_account(t.user)

            # If previously settled (success -> reversed), pull back from PAYSTACK_CASH; else from TRANSFERS_IN_FLIGHT
            if res.status == Transfer.Status.REVERSED and t.journal_was_settled():
                post_journal(
                    reference=f"reversal:{t.reference}",
                    kind="reversal",
                    lines=[(cash, t.amount_minor, 0), (user_salary, 0, t.amount_minor)],
                    financial_transaction=txn,
                    memo=f"Transfer reversed ({t.reference})",
                )
            else:
                post_journal(
                    reference=f"release:{t.reference}",
                    kind="transfer_release",
                    lines=[(in_flight, t.amount_minor, 0), (user_salary, 0, t.amount_minor)],
                    financial_transaction=txn,
                    memo=f"Reserved transfer funds released ({t.reference})",
                )
            txn.status = (
                FinancialTransaction.Status.REVERSED
                if res.status == Transfer.Status.REVERSED
                else FinancialTransaction.Status.FAILED
            )
            txn.failure_reason = t.last_error
            notify(
                user=t.user,
                notif_type="transfer_failed",
                title="Beneficiary transfer failed" if res.status == Transfer.Status.FAILED else "Transfer reversed",
                body=f"Transfer of {format_minor(t.amount_minor, t.currency)} to {t.beneficiary.name} {res.status}. Funds returned to salary account.",
                dedupe_key=f"transfer_{res.status}:{t.reference}",
                data={"transaction_reference": txn.reference},
                email_template="transfer_failed",
                email_subject=f"Transfer {res.status} — {t.beneficiary.name}",
                email_context={
                    "first_name": t.user.first_name,
                    "reference": txn.reference,
                    "destination": t.beneficiary.name,
                    "amount_formatted": format_minor(t.amount_minor, t.currency),
                    "status": res.status.capitalize(),
                    "reason": t.last_error,
                },
                mandatory=True,
            )

        else:
            txn.status = FinancialTransaction.Status.PENDING

        t.save()
        txn.save()
        audit(
            f"transfer.{res.status}",
            actor=t.user,
            target=t,
            metadata={"reference": t.reference, "amount_minor": t.amount_minor},
        )
        if t.execution_id:
            sync_execution_from_transfer(t)

        return t


def _journal_was_settled(self) -> bool:
    from apps.ledger.models import JournalEntry

    return JournalEntry.objects.filter(reference=f"settle:{self.reference}").exists()


Transfer.journal_was_settled = _journal_was_settled


def dispatch_transfer(transfer_id, *, provider=None) -> Transfer | None:
    """Send a queued/retrying transfer to provider using its deterministic reference (FR-28)."""
    with transaction.atomic():
        t = Transfer.objects.select_for_update().select_related("user", "beneficiary").filter(id=transfer_id).first()
        if not t or t.status not in (Transfer.Status.QUEUED, Transfer.Status.RETRYING):
            return t
        try:
            require_financial_eligibility(t.user, amount_minor=t.amount_minor, outflow=True)
        except LimitExceeded as exc:
            t.attempts += 1
            t.save(update_fields=["attempts", "updated_at"])
            return apply_transfer_result(t.id, TransferResult(status="failed", failure_reason=str(exc.detail)))

        t.attempts += 1
        t.next_attempt_at = None
        t.save(update_fields=["attempts", "next_attempt_at", "updated_at"])

    provider = provider or payment_provider_for(t.user)
    req = TransferRequest(
        reference=t.reference,
        amount_minor=t.amount_minor,
        currency=t.currency,
        recipient_code=t.beneficiary.provider_recipient_code,
        reason=t.beneficiary.narration or f"PaySplit to {t.beneficiary.name}",
    )

    try:
        res = provider.transfer(req)
        return apply_transfer_result(t.id, res)
    except ProviderTimeout as exc:
        # Outcome uncertain — mark UNKNOWN and reconcile before ever retrying!
        with transaction.atomic():
            t = Transfer.objects.select_for_update().get(id=transfer_id)
            _transition_transfer(t, Transfer.Status.UNKNOWN)
            t.last_error = f"Timeout awaiting provider confirmation: {exc}"[:255]
            t.save(update_fields=["status", "last_error", "updated_at"])
        return t
    except ProviderUnavailable as exc:
        _schedule_retry(transfer_id, str(exc.detail))
        return Transfer.objects.get(id=transfer_id)
    except ProviderError as exc:
        if "duplicate" in exc.message.lower() or "reference" in exc.message.lower():
            # Already received by provider — reconcile instead of duplicating
            verified = provider.verify_transfer(t.reference)
            if verified.status != "not_found":
                return apply_transfer_result(t.id, verified)
        if exc.status in (400, 401, 403, 422):
            return apply_transfer_result(t.id, TransferResult(status="failed", failure_reason=exc.message))
        _schedule_retry(transfer_id, exc.message)
        return Transfer.objects.get(id=transfer_id)


def dispatch_transfers_for_execution(execution_id) -> None:
    for tid in Transfer.objects.filter(execution_id=execution_id, status=Transfer.Status.QUEUED).values_list("id", flat=True):
        dispatch_transfer(tid)


def dispatch_due_transfers() -> int:
    now = timezone.now()
    qs = Transfer.objects.filter(
        status__in=[Transfer.Status.QUEUED, Transfer.Status.RETRYING],
    ).filter(models_q_due(now))
    count = 0
    for tid in qs.values_list("id", flat=True)[:30]:
        dispatch_transfer(tid)
        count += 1
    return count


def models_q_due(now):
    from django.db.models import Q

    return Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now)


def reconcile_pending_transfers(*, min_age_minutes: int = 5, provider=None) -> int:
    """Reconcile pending/unknown transfers with provider before retrying (FR-28)."""
    cutoff = timezone.now() - timedelta(minutes=min_age_minutes)
    qs = Transfer.objects.filter(
        status__in=[Transfer.Status.PENDING, Transfer.Status.UNKNOWN],
        updated_at__lte=cutoff,
    )
    provider = provider or payment_provider_for()
    checked = 0
    for t in qs[:30]:
        checked += 1
        try:
            res = provider.verify_transfer(t.reference)
        except (ProviderTimeout, ProviderUnavailable, ProviderError):
            continue
        if res.status == "not_found":
            # Provider confirmed it never received the transfer — safe to retry with same reference
            _schedule_retry(t.id, "Not found at provider during reconciliation; scheduling retry.")
        else:
            apply_transfer_result(t.id, res)
    return checked


def handle_payment_event(event: NormalizedPaymentEvent, *, provider=None) -> None:
    if event.kind == "salary_received":
        ingest_salary(event.data, provider=provider)
    elif event.kind == "transfer_update":
        ref = event.data.get("reference")
        if not ref:
            return
        t = Transfer.objects.filter(reference=ref).first()
        if not t:
            logger.warning("transfer_webhook_unknown_reference", extra={"reference": ref})
            return
        apply_transfer_result(
            t.id,
            TransferResult(
                status=event.data["status"],
                provider_reference=event.data.get("provider_reference", ""),
                provider_transfer_code=event.data.get("provider_transfer_code", ""),
                fee_minor=int(event.data.get("fee_minor") or 0),
                failure_reason=event.data.get("failure_reason", ""),
            ),
        )
    elif event.kind == "va_assigned":
        cust = event.data.get("customer_code")
        sa = SalaryAccount.objects.select_related("user").filter(provider_customer_code=cust).first()
        if sa:
            sa.status = SalaryAccount.Status.ACTIVE
            sa.provider_account_id = event.data.get("provider_account_id", "") or sa.provider_account_id
            sa.account_number = event.data.get("account_number", "") or sa.account_number
            sa.account_name = event.data.get("account_name", "") or sa.account_name
            sa.bank_name = event.data.get("bank_name", "") or sa.bank_name
            sa.failure_reason = ""
            sa.save()
    elif event.kind == "va_failed":
        cust = event.data.get("customer_code")
        sa = SalaryAccount.objects.filter(provider_customer_code=cust).first()
        if sa and sa.status != SalaryAccount.Status.ACTIVE:
            sa.status = SalaryAccount.Status.FAILED
            sa.failure_reason = event.data.get("reason", "Assignment failed")[:255]
            sa.save()
