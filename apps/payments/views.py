import hashlib
import json
import logging

from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.permissions import IsCustomer
from apps.payments.models import SalaryAccount, WebhookEvent
from apps.payments.paystack.adapter import PaystackProvider
from apps.payments.serializers import SalaryAccountSerializer
from apps.payments.services import handle_payment_event, provision_salary_account

logger = logging.getLogger(__name__)

_WEBHOOK_REDACT_KEYS = {"authorization", "bvn", "nin", "secret", "password", "card"}


def _sanitize_webhook_payload(obj):
    if isinstance(obj, dict):
        return {
            k: ("[REDACTED]" if str(k).lower() in _WEBHOOK_REDACT_KEYS else _sanitize_webhook_payload(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_sanitize_webhook_payload(v) for v in obj]
    return obj


@extend_schema(tags=["Salary Account"], responses={200: SalaryAccountSerializer})
class SalaryAccountDetailView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        sa = SalaryAccount.objects.select_related("ledger_account").filter(user=request.user).first()
        if not sa:
            kyc = getattr(request.user, "kyc", None)
            kyc_status = kyc.status if kyc else "not_started"
            return Response(
                {
                    "status": "not_provisioned",
                    "account_number": "",
                    "account_name": "",
                    "bank_name": "",
                    "currency": "NGN",
                    "balance_minor": 0,
                    "next_step": (
                        "Complete identity verification to receive your dedicated salary account."
                        if kyc_status != "approved"
                        else "Call POST /api/v1/salary-account/provision to provision your salary account."
                    ),
                }
            )
        return Response(SalaryAccountSerializer(sa).data)


@extend_schema(tags=["Salary Account"], request=None, responses={200: SalaryAccountSerializer})
class SalaryAccountProvisionView(APIView):
    permission_classes = [IsCustomer]
    throttle_scope = "otp"

    def post(self, request):
        sa = provision_salary_account(request.user, request=request)
        return Response(SalaryAccountSerializer(sa).data)


@csrf_exempt
@require_POST
def paystack_webhook(request):
    provider = PaystackProvider()
    if not provider.verify_webhook(body=request.body, headers=request.headers):
        return HttpResponse(status=401)

    try:
        payload = json.loads(request.body)
    except ValueError:
        return HttpResponse(status=400)

    data = payload.get("data") or {}
    dedupe_raw = f"{payload.get('event', '')}|{data.get('id', '')}|{data.get('reference', '')}|{data.get('status', '')}"
    dedupe_key = hashlib.sha256(dedupe_raw.encode()).hexdigest()

    evt, created = WebhookEvent.objects.get_or_create(
        provider="paystack",
        dedupe_key=dedupe_key,
        defaults={
            "event_type": str(payload.get("event") or ""),
            "payload": _sanitize_webhook_payload(payload),
        },
    )
    if not created and evt.processed_at is not None:
        return HttpResponse(status=200)

    try:
        normalized = provider.parse_webhook(payload)
        handle_payment_event(normalized, provider=provider)
        evt.processed_at = timezone.now()
        evt.error = ""
        evt.save(update_fields=["processed_at", "error"])
    except Exception as exc:  # noqa: BLE001
        logger.exception("paystack_webhook_processing_error", extra={"event": evt.event_type})
        evt.error = repr(exc)[:2000]
        evt.save(update_fields=["error"])
        return HttpResponse(status=500)

    return HttpResponse(status=200)
