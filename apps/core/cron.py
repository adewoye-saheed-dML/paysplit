"""Cron tick endpoint + runner for missed runs, transfer retries, webhooks, reconciliation, and emails."""
import hmac
import logging
from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.notifications.services import (
    retry_failed_emails,
    send_monthly_split_summaries,
    send_upcoming_split_reminders,
)
from apps.payments.models import WebhookEvent
from apps.payments.paystack.adapter import PaystackProvider
from apps.payments.reconciliation import reconcile_ledger_invariants
from apps.payments.services import dispatch_due_transfers, handle_payment_event, reconcile_pending_transfers
from apps.splits.services import process_missed_auto_splits

logger = logging.getLogger(__name__)
ADVISORY_LOCK_ID = 948271


def _reprocess_failed_webhooks() -> int:
    cutoff = timezone.now() - timedelta(minutes=1)
    events = WebhookEvent.objects.filter(processed_at__isnull=True, received_at__lte=cutoff)[:20]
    provider = PaystackProvider()
    reprocessed = 0
    for evt in events:
        if evt.provider != "paystack":
            continue
        try:
            handle_payment_event(provider.parse_webhook(evt.payload), provider=provider)
            evt.processed_at = timezone.now()
            evt.error = ""
            evt.save(update_fields=["processed_at", "error"])
            reprocessed += 1
        except Exception as exc:  # noqa: BLE001
            evt.error = repr(exc)[:2000]
            evt.save(update_fields=["error"])
    return reprocessed


def run_cron_tick(*, include_provider_recon: bool = False) -> dict:
    """Execute all periodic background reliability tasks idempotently."""
    locked = True
    if connection.vendor == "postgresql":
        with connection.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(%s)", [ADVISORY_LOCK_ID])
            locked = bool(cur.fetchone()[0])
    if not locked:
        return {"skipped": True, "reason": "lock_held"}

    try:
        result = {
            "missed_splits": process_missed_auto_splits(),
            "reprocessed_webhooks": _reprocess_failed_webhooks(),
            "dispatched_transfers": dispatch_due_transfers(),
            "reconciled_transfers": reconcile_pending_transfers(),
            "retried_emails": retry_failed_emails(),
            "upcoming_reminders": send_upcoming_split_reminders(),
            "monthly_summaries": send_monthly_split_summaries(),
            "ledger_issues": len(reconcile_ledger_invariants()),
        }
        if include_provider_recon:
            from apps.payments.reconciliation import reconcile_with_provider

            result["provider_reconciliation"] = reconcile_with_provider()
        logger.info("cron_tick_completed", extra=result)
        return result
    finally:
        if connection.vendor == "postgresql":
            with connection.cursor() as cur:
                cur.execute("SELECT pg_advisory_unlock(%s)", [ADVISORY_LOCK_ID])


@csrf_exempt
@require_POST
def cron_tick_view(request):
    expected = settings.CRON_SECRET
    provided = request.headers.get("X-Cron-Secret", "")
    if not expected or not hmac.compare_digest(provided, expected):
        return JsonResponse({"error": {"code": "permission_denied", "message": "Invalid cron secret.", "details": {}}}, status=403)
    include_recon = request.GET.get("reconcile") in ("1", "true")
    result = run_cron_tick(include_provider_recon=include_recon)
    return JsonResponse(result)
