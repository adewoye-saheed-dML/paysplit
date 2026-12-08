"""Split rule management and execution orchestration (FR-14..FR-20)."""
import logging
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.services import current_pay_cycle
from apps.audit.services import audit
from apps.beneficiaries.models import Beneficiary
from apps.core.crypto import mask
from apps.core.eligibility import require_financial_eligibility
from apps.core.exceptions import Conflict, DomainError, KycRequired, SalaryAccountNotReady
from apps.core.money import BPS_DENOMINATOR, format_minor, percent_of
from apps.core.refs import generate_reference
from apps.ledger.models import LedgerAccount
from apps.ledger.services import (
    get_balance,
    get_or_create_salary_ledger_account,
    get_or_create_wallet_ledger_account,
    get_system_account,
    get_user_salary_balance,
    post_journal,
)
from apps.notifications.services import notify
from apps.payments.models import SalaryPayment, Transfer
from apps.payments.services import dispatch_transfers_for_execution
from apps.splits.engine import RuleSnapshot, plan_split
from apps.splits.models import SplitAllocation, SplitExecution, SplitRule
from apps.wallets.models import Wallet

logger = logging.getLogger(__name__)


class OverAllocationError(DomainError):
    status_code = 422
    default_code = "over_allocation"
    default_detail = "Active split rules exceed 100% or your last confirmed salary."


class NothingToSplitError(Conflict):
    default_code = "no_unallocated_funds"
    default_detail = "There are no confirmed, unallocated salary funds available to split."


class NoActiveRulesError(Conflict):
    default_code = "no_active_rules"
    default_detail = "You do not have any active split rules to execute."


def _rule_snapshot(rule: SplitRule) -> RuleSnapshot:
    return RuleSnapshot(
        rule_id=str(rule.id),
        priority=rule.priority,
        created_at=rule.created_at,
        method=rule.method,
        fixed_amount_minor=rule.fixed_amount_minor,
        percentage_bps=rule.percentage_bps,
        destination_type=rule.destination_type,
    )


def _destination_label(rule: SplitRule) -> str:
    if rule.destination_type == SplitRule.DestinationType.WALLET and rule.wallet:
        return f"Wallet: {rule.wallet.name}"
    if rule.beneficiary:
        return f"{rule.beneficiary.name} ({rule.beneficiary.bank_name} {mask(rule.beneficiary.account_number_last4)})"
    return "Unknown destination"


def validate_no_over_allocation(user, candidate_rule: SplitRule | None = None) -> None:
    """Ensure active rules never exceed 100% total percentage or the user's last confirmed salary."""
    active_rules = list(
        SplitRule.objects.filter(user=user, status=SplitRule.Status.ACTIVE, is_deleted=False)
    )
    if candidate_rule is not None:
        active_rules = [r for r in active_rules if r.id != candidate_rule.id] + [candidate_rule]

    total_bps = sum(r.percentage_bps or 0 for r in active_rules if r.method == SplitRule.Method.PERCENTAGE)
    if total_bps > BPS_DENOMINATOR:
        raise OverAllocationError(
            "Total percentage across active rules cannot exceed 100%.",
            details={"total_percentage_bps": total_bps, "max_bps": BPS_DENOMINATOR},
        )

    last_salary = (
        SalaryPayment.objects.filter(user=user, status=SalaryPayment.Status.CONFIRMED)
        .order_by("-received_at")
        .first()
    )
    if last_salary:
        base = last_salary.amount_minor
        projected = sum(
            (r.fixed_amount_minor or 0)
            if r.method == SplitRule.Method.FIXED
            else percent_of(base, r.percentage_bps or 0)
            for r in active_rules
        )
        if projected > base:
            raise OverAllocationError(
                "Total active split rules exceed your last confirmed salary.",
                details={"projected_minor": projected, "last_salary_minor": base},
            )


def create_split_rule(
    *,
    user,
    name: str,
    destination_type: str,
    destination_id,
    method: str,
    fixed_amount_minor: int | None,
    percentage_bps: int | None,
    priority: int,
    request=None,
) -> SplitRule:
    """Create a draft split rule enforcing one rule per Wallet or Beneficiary (FR-14)."""
    wallet = None
    beneficiary = None
    if destination_type == SplitRule.DestinationType.WALLET:
        wallet = Wallet.objects.filter(id=destination_id, user=user, is_archived=False).first()
        if not wallet:
            raise DomainError("Selected wallet was not found.", code="destination_not_found")
        existing = SplitRule.objects.filter(wallet=wallet, is_deleted=False).first()
    else:
        beneficiary = Beneficiary.objects.filter(id=destination_id, user=user, is_archived=False).first()
        if not beneficiary:
            raise DomainError("Selected beneficiary was not found.", code="destination_not_found")
        existing = SplitRule.objects.filter(beneficiary=beneficiary, is_deleted=False).first()

    if existing:
        raise Conflict(
            "This destination already has a split rule. Reconfigure the existing rule instead.",
            code="rule_exists_for_destination",
            details={"existing_rule_id": str(existing.id)},
        )

    rule = SplitRule.objects.create(
        user=user,
        name=name.strip(),
        destination_type=destination_type,
        wallet=wallet,
        beneficiary=beneficiary,
        method=method,
        fixed_amount_minor=fixed_amount_minor if method == SplitRule.Method.FIXED else None,
        percentage_bps=percentage_bps if method == SplitRule.Method.PERCENTAGE else None,
        priority=priority,
        status=SplitRule.Status.DRAFT,
    )
    audit(
        "rule.created",
        actor=user,
        target=rule,
        metadata={"name": rule.name, "method": method, "priority": priority, "destination_type": destination_type},
        request=request,
    )
    return rule


def update_split_rule(*, rule: SplitRule, data: dict, request=None) -> SplitRule:
    before = {
        "name": rule.name,
        "method": rule.method,
        "fixed_amount_minor": rule.fixed_amount_minor,
        "percentage_bps": rule.percentage_bps,
        "priority": rule.priority,
    }
    for field in ("name", "method", "fixed_amount_minor", "percentage_bps", "priority"):
        if field in data:
            val = data[field]
            setattr(rule, field, val.strip() if isinstance(val, str) else val)

    if rule.method == SplitRule.Method.FIXED:
        rule.percentage_bps = None
    else:
        rule.fixed_amount_minor = None

    if rule.status == SplitRule.Status.ACTIVE:
        validate_no_over_allocation(rule.user, candidate_rule=rule)

    rule.save()
    audit(
        "rule.updated",
        actor=rule.user,
        target=rule,
        metadata={
            "before": before,
            "after": {
                "name": rule.name,
                "method": rule.method,
                "fixed_amount_minor": rule.fixed_amount_minor,
                "percentage_bps": rule.percentage_bps,
                "priority": rule.priority,
            },
        },
        request=request,
    )
    return rule


def activate_or_resume_rule(*, rule: SplitRule, request=None) -> SplitRule:
    """Activate a draft rule or resume a paused rule (FR-06, FR-16, FR-17)."""
    require_financial_eligibility(rule.user)
    if rule.destination_type == SplitRule.DestinationType.WALLET and (not rule.wallet or rule.wallet.is_archived):
        raise Conflict("Cannot activate a rule whose wallet has been archived.", code="destination_archived")
    if rule.destination_type == SplitRule.DestinationType.BENEFICIARY and (
        not rule.beneficiary or rule.beneficiary.is_archived
    ):
        raise Conflict("Cannot activate a rule whose beneficiary has been removed.", code="destination_archived")

    validate_no_over_allocation(rule.user, candidate_rule=rule)
    prev = rule.status
    rule.status = SplitRule.Status.ACTIVE
    rule.save(update_fields=["status", "updated_at"])
    audit("rule.activated" if prev == SplitRule.Status.DRAFT else "rule.resumed", actor=rule.user, target=rule, request=request)
    return rule


def pause_rule(*, rule: SplitRule, request=None) -> SplitRule:
    rule.status = SplitRule.Status.PAUSED
    rule.save(update_fields=["status", "updated_at"])
    audit("rule.paused", actor=rule.user, target=rule, request=request)
    return rule


def delete_rule(*, rule: SplitRule, request=None) -> None:
    """Soft-delete rule while keeping all past SplitAllocation history intact (FR-17, FR-20)."""
    rule.is_deleted = True
    rule.status = SplitRule.Status.PAUSED
    rule.save(update_fields=["is_deleted", "status", "updated_at"])
    audit("rule.deleted", actor=rule.user, target=rule, request=request)


def preview_split(user) -> dict:
    """Dry-run of active rules against currently unallocated confirmed salary (FR-18)."""
    payments = list(
        SalaryPayment.objects.filter(
            user=user,
            status=SalaryPayment.Status.CONFIRMED,
            split_status=SalaryPayment.SplitStatus.UNPROCESSED,
        )
    )
    if not payments:
        raise NothingToSplitError()

    rules = list(
        SplitRule.objects.select_related("wallet", "beneficiary").filter(
            user=user, status=SplitRule.Status.ACTIVE, is_deleted=False
        )
    )
    if not rules:
        raise NoActiveRulesError()

    base = sum(p.amount_minor for p in payments)
    available = min(base, get_user_salary_balance(user))
    planned, remaining = plan_split(base_minor=base, available_minor=available, rules=[_rule_snapshot(r) for r in rules])
    by_id = {str(r.id): r for r in rules}

    return {
        "base_amount_minor": base,
        "available_amount_minor": available,
        "projected_remaining_minor": remaining,
        "currency": settings.CURRENCY,
        "allocations": [
            {
                "rule_id": p.rule_id,
                "rule_name": by_id[p.rule_id].name,
                "priority": by_id[p.rule_id].priority,
                "destination_type": by_id[p.rule_id].destination_type,
                "destination_label": _destination_label(by_id[p.rule_id]),
                "method": by_id[p.rule_id].method,
                "requested_minor": p.requested_minor,
                "will_allocate_minor": p.allocated_minor,
                "status": "will_execute" if p.status == "planned" else "will_skip",
                "skip_reason": p.skip_reason,
            }
            for p in planned
        ],
    }


def _recompute_execution(execution: SplitExecution) -> SplitExecution:
    """Compute overall status & totals from allocations (FR-19)."""
    from apps.adminpanel.models import AdminPayinRun

    allocs = list(execution.allocations.all())
    wallet_total = sum(
        a.allocated_minor
        for a in allocs
        if a.destination_type == SplitRule.DestinationType.WALLET and a.status == SplitAllocation.Status.SUCCESSFUL
    )
    benef_total = sum(
        a.allocated_minor
        for a in allocs
        if a.destination_type == SplitRule.DestinationType.BENEFICIARY and a.status == SplitAllocation.Status.SUCCESSFUL
    )
    has_pending = any(a.status == SplitAllocation.Status.PENDING for a in allocs)
    success_count = sum(1 for a in allocs if a.status == SplitAllocation.Status.SUCCESSFUL)
    skipped_or_failed = sum(1 for a in allocs if a.status in (SplitAllocation.Status.SKIPPED, SplitAllocation.Status.FAILED))

    if has_pending:
        new_status = SplitExecution.Status.PENDING
    elif success_count > 0 and skipped_or_failed == 0:
        new_status = SplitExecution.Status.SUCCESSFUL
    elif success_count > 0:
        new_status = SplitExecution.Status.PARTIALLY_COMPLETED
    else:
        new_status = SplitExecution.Status.FAILED

    was_final = execution.completed_at is not None
    execution.total_wallets_minor = wallet_total
    execution.total_beneficiaries_minor = benef_total
    execution.remaining_minor = max(0, execution.base_amount_minor - wallet_total - benef_total)
    execution.status = new_status
    if not has_pending and execution.completed_at is None:
        execution.completed_at = timezone.now()
    execution.save(
        update_fields=[
            "total_wallets_minor",
            "total_beneficiaries_minor",
            "remaining_minor",
            "status",
            "completed_at",
        ]
    )

    if not has_pending and not was_final:
        # Update any linked AdminPayinRun
        AdminPayinRun.objects.filter(salary_payment__split_execution=execution).update(
            status=AdminPayinRun.Status.SPLIT_COMPLETED
        )
        skipped_count = sum(1 for a in allocs if a.status == SplitAllocation.Status.SKIPPED)
        notify(
            user=execution.user,
            notif_type="split_executed",
            title=f"Salary split {execution.get_status_display()}",
            body=(
                f"Split {execution.reference}: {format_minor(wallet_total)} to Wallets, "
                f"{format_minor(benef_total)} to Beneficiaries, {format_minor(execution.remaining_minor)} remaining."
            ),
            dedupe_key=f"split_final:{execution.id}",
            data={"execution_id": str(execution.id), "reference": execution.reference, "status": execution.status},
            email_template="split_executed",
            email_subject=f"Salary split {execution.get_status_display()} ({execution.reference})",
            email_context={
                "first_name": execution.user.first_name,
                "reference": execution.reference,
                "status": execution.get_status_display(),
                "base_formatted": format_minor(execution.base_amount_minor, execution.currency),
                "wallets_formatted": format_minor(wallet_total, execution.currency),
                "beneficiaries_formatted": format_minor(benef_total, execution.currency),
                "remaining_formatted": format_minor(execution.remaining_minor, execution.currency),
                "skipped_count": skipped_count,
            },
            mandatory=True,
        )
    return execution


def execute_split(
    *,
    user,
    trigger: str,
    payment_ids: list | None = None,
    pay_cycle: str | None = None,
    idempotency_key: str | None = None,
    initiated_by=None,
    request=None,
) -> SplitExecution:
    """Execute active split rules atomically against confirmed, unallocated salary funds (FR-18, FR-19)."""
    from apps.transactions.models import FinancialTransaction

    require_financial_eligibility(user)

    with transaction.atomic():
        if idempotency_key:
            existing = SplitExecution.objects.filter(user=user, idempotency_key=idempotency_key).first()
            if existing:
                return existing

        salary_acct = get_or_create_salary_ledger_account(user)
        salary_acct = LedgerAccount.objects.select_for_update().get(pk=salary_acct.pk)

        qs = SalaryPayment.objects.select_for_update().filter(
            user=user,
            status=SalaryPayment.Status.CONFIRMED,
            split_status=SalaryPayment.SplitStatus.UNPROCESSED,
        )
        if payment_ids is not None:
            qs = qs.filter(id__in=payment_ids)
        payments = list(qs)
        if not payments:
            raise NothingToSplitError()

        rules = list(
            SplitRule.objects.select_related("wallet", "beneficiary").filter(
                user=user, status=SplitRule.Status.ACTIVE, is_deleted=False
            )
        )
        if not rules:
            raise NoActiveRulesError()

        base = sum(p.amount_minor for p in payments)
        available = min(base, get_balance(salary_acct))
        if available <= 0:
            raise NothingToSplitError()

        planned, _ = plan_split(base_minor=base, available_minor=available, rules=[_rule_snapshot(r) for r in rules])
        cycle = pay_cycle or payments[0].pay_cycle or current_pay_cycle(user)
        primary_payment = payments[0]

        execution = SplitExecution.objects.create(
            reference=generate_reference("SPX"),
            user=user,
            trigger=trigger,
            pay_cycle=cycle,
            currency=settings.CURRENCY,
            base_amount_minor=base,
            idempotency_key=idempotency_key,
            initiated_by=initiated_by or user,
            status=SplitExecution.Status.PENDING,
        )

        by_id = {str(r.id): r for r in rules}
        in_flight = get_system_account("TRANSFERS_IN_FLIGHT", settings.CURRENCY)

        for p in planned:
            rule = by_id[p.rule_id]
            dest_label = _destination_label(rule)
            alloc_val = rule.fixed_amount_minor if rule.method == SplitRule.Method.FIXED else rule.percentage_bps

            alloc = SplitAllocation(
                execution=execution,
                rule=rule,
                rule_name=rule.name,
                priority=rule.priority,
                method=rule.method,
                allocation_value=int(alloc_val or 0),
                destination_type=rule.destination_type,
                destination_label=dest_label,
                wallet=rule.wallet,
                beneficiary=rule.beneficiary,
                requested_minor=p.requested_minor,
                available_before_minor=p.available_before_minor,
            )

            if p.status == "skipped":
                alloc.status = SplitAllocation.Status.SKIPPED
                alloc.skip_reason = p.skip_reason or "insufficient_funds"
                alloc.allocated_minor = 0
                alloc.save()
                if alloc.skip_reason == "insufficient_funds":
                    notify(
                        user=user,
                        notif_type="insufficient_funds",
                        title=f"Rule skipped — {rule.name}",
                        body=(
                            f"Requested {format_minor(p.requested_minor)} but only "
                            f"{format_minor(p.available_before_minor)} remained."
                        ),
                        dedupe_key=f"skipped:{execution.id}:{rule.id}",
                        data={"execution_id": str(execution.id), "rule_id": str(rule.id)},
                        mandatory=True,
                    )
            elif rule.destination_type == SplitRule.DestinationType.WALLET:
                wallet_acct = get_or_create_wallet_ledger_account(rule.wallet)
                txn = FinancialTransaction.objects.create(
                    reference=generate_reference("WAL"),
                    user=user,
                    type=FinancialTransaction.Type.WALLET_ALLOCATION,
                    status=FinancialTransaction.Status.SUCCESS,
                    amount_minor=p.allocated_minor,
                    currency=settings.CURRENCY,
                    description=f"Split allocation to {rule.wallet.name} ({rule.name})",
                    source_label="Salary Collection Account",
                    destination_label=dest_label,
                    wallet=rule.wallet,
                    split_execution=execution,
                    split_rule_name=rule.name,
                    salary_payment=primary_payment,
                )
                post_journal(
                    reference=f"alloc:{execution.id}:{rule.id}",
                    kind="wallet_allocation",
                    lines=[(salary_acct, p.allocated_minor, 0), (wallet_acct, 0, p.allocated_minor)],
                    financial_transaction=txn,
                    memo=f"Split {execution.reference} -> Wallet {rule.wallet.name}",
                )
                alloc.status = SplitAllocation.Status.SUCCESSFUL
                alloc.allocated_minor = p.allocated_minor
                alloc.financial_transaction = txn
                alloc.save()
            else:
                # Beneficiary payout: reserve funds into TRANSFERS_IN_FLIGHT, dispatch provider transfer after commit
                transfer_ref = f"ps-{execution.id.hex[:12]}-{rule.id.hex[:12]}"
                txn = FinancialTransaction.objects.create(
                    reference=generate_reference("TRF"),
                    user=user,
                    type=FinancialTransaction.Type.BENEFICIARY_TRANSFER,
                    status=FinancialTransaction.Status.PENDING,
                    amount_minor=p.allocated_minor,
                    currency=settings.CURRENCY,
                    description=f"Beneficiary transfer to {rule.beneficiary.name} ({rule.name})",
                    source_label="Salary Collection Account",
                    destination_label=dest_label,
                    beneficiary=rule.beneficiary,
                    split_execution=execution,
                    split_rule_name=rule.name,
                    salary_payment=primary_payment,
                )
                post_journal(
                    reference=f"reserve:{execution.id}:{rule.id}",
                    kind="transfer_reserve",
                    lines=[(salary_acct, p.allocated_minor, 0), (in_flight, 0, p.allocated_minor)],
                    financial_transaction=txn,
                    memo=f"Reserve funds for transfer {transfer_ref}",
                )
                Transfer.objects.create(
                    reference=transfer_ref,
                    provider=rule.beneficiary.provider,
                    user=user,
                    beneficiary=rule.beneficiary,
                    execution=execution,
                    financial_transaction=txn,
                    amount_minor=p.allocated_minor,
                    currency=settings.CURRENCY,
                    status=Transfer.Status.QUEUED,
                )
                alloc.status = SplitAllocation.Status.PENDING
                alloc.allocated_minor = p.allocated_minor
                alloc.financial_transaction = txn
                alloc.save()

        SalaryPayment.objects.filter(id__in=[p.id for p in payments]).update(
            split_status=SalaryPayment.SplitStatus.PROCESSED,
            split_execution=execution,
        )
        _recompute_execution(execution)
        audit(
            f"split.execute.{trigger}",
            actor=initiated_by or user,
            target=execution,
            metadata={"reference": execution.reference, "base_minor": base, "status": execution.status},
            request=request,
        )

        exec_id = execution.id
        transaction.on_commit(lambda: dispatch_transfers_for_execution(exec_id))

    return execution


def auto_split_for_payment(salary_payment_id, *, is_admin_payin: bool = False) -> SplitExecution | None:
    """Automatic split triggered by a confirmed salary payment (FR-18, FR-32)."""
    sp = SalaryPayment.objects.select_related("user").filter(id=salary_payment_id).first()
    if not sp or sp.split_status != SalaryPayment.SplitStatus.UNPROCESSED:
        return None

    trigger = SplitExecution.Trigger.ADMIN_PAYIN if is_admin_payin else SplitExecution.Trigger.AUTO
    try:
        return execute_split(
            user=sp.user,
            trigger=trigger,
            payment_ids=[sp.id],
            pay_cycle=sp.pay_cycle,
        )
    except IntegrityError:
        # One auto execution already ran for this user + pay_cycle — funds remain available for Run Now
        logger.info("auto_split_already_ran_for_cycle", extra={"user_id": str(sp.user_id), "pay_cycle": sp.pay_cycle})
        return None
    except (KycRequired, SalaryAccountNotReady, NoActiveRulesError, NothingToSplitError) as exc:
        logger.info("auto_split_not_run", extra={"salary_payment_id": str(sp.id), "reason": str(exc.detail)})
        notify(
            user=sp.user,
            notif_type="split_not_run",
            title="Salary received — split not executed",
            body=str(exc.detail),
            dedupe_key=f"split_not_run:{sp.id}",
            email_template="split_not_run",
            email_subject="Action needed: your salary split did not run automatically",
            email_context={
                "first_name": sp.user.first_name,
                "reference": sp.provider_reference,
                "reason": str(exc.detail),
            },
            mandatory=True,
        )
        return None


def sync_execution_from_transfer(transfer: Transfer) -> None:
    """Update SplitAllocation and recompute SplitExecution when a Transfer updates."""
    if not transfer.execution_id:
        return
    alloc = SplitAllocation.objects.filter(
        execution_id=transfer.execution_id,
        financial_transaction_id=transfer.financial_transaction_id,
    ).first()
    if not alloc:
        return

    if transfer.status == Transfer.Status.SUCCESS:
        alloc.status = SplitAllocation.Status.SUCCESSFUL
        alloc.allocated_minor = transfer.amount_minor
        alloc.failure_reason = ""
    elif transfer.status in (Transfer.Status.FAILED, Transfer.Status.REVERSED):
        alloc.status = SplitAllocation.Status.FAILED
        alloc.allocated_minor = 0
        alloc.failure_reason = transfer.last_error
    else:
        alloc.status = SplitAllocation.Status.PENDING
    alloc.save(update_fields=["status", "allocated_minor", "failure_reason"])

    execution = SplitExecution.objects.select_for_update().get(id=transfer.execution_id)
    _recompute_execution(execution)


def process_missed_auto_splits(*, min_age_minutes: int = 2) -> int:
    """Missed-run recovery (Scope §5): run auto-split for confirmed payments that didn't trigger."""
    cutoff = timezone.now() - timedelta(minutes=min_age_minutes)
    qs = SalaryPayment.objects.filter(
        status=SalaryPayment.Status.CONFIRMED,
        split_status=SalaryPayment.SplitStatus.UNPROCESSED,
        created_at__lte=cutoff,
    )[:20]
    processed = 0
    for sp in qs:
        already_ran = SplitExecution.objects.filter(
            user=sp.user, pay_cycle=sp.pay_cycle, trigger=SplitExecution.Trigger.AUTO
        ).exists()
        if already_ran and sp.source != SalaryPayment.Source.ADMIN_PAYIN:
            continue
        res = auto_split_for_payment(sp.id, is_admin_payin=(sp.source == SalaryPayment.Source.ADMIN_PAYIN))
        if res:
            processed += 1
    return processed
