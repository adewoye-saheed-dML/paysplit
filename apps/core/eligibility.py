"""Backend enforcement of KYC eligibility and tiered transaction limits (FR-06)."""
from datetime import datetime, time
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.core.exceptions import KycRequired, LimitExceeded, SalaryAccountNotReady


def user_tier(user) -> str:
    kyc = getattr(user, "kyc", None)
    if kyc is not None and kyc.status == "approved":
        return "verified"
    return "unverified"


def limits_for_user(user) -> dict:
    t = user_tier(user)
    lim = settings.LIMITS[t]
    used = outflow_today_minor(user)
    return {
        "tier": t,
        "currency": settings.CURRENCY,
        "per_transfer_minor": lim["per_transfer"],
        "daily_outflow_minor": lim["daily_outflow"],
        "used_today_minor": used,
        "remaining_today_minor": max(0, lim["daily_outflow"] - used),
    }


def outflow_today_minor(user) -> int:
    from apps.payments.models import Transfer

    tz = ZoneInfo(user.timezone or settings.TIME_ZONE)
    local_today = timezone.now().astimezone(tz).date()
    start = datetime.combine(local_today, time.min, tzinfo=tz)
    agg = Transfer.objects.filter(
        user=user,
        created_at__gte=start,
        status__in=["queued", "pending", "retrying", "unknown", "success"],
    ).aggregate(total=Coalesce(Sum("amount_minor"), 0))
    return int(agg["total"])


def require_kyc_approved(user) -> None:
    if user_tier(user) != "verified":
        kyc = getattr(user, "kyc", None)
        status_val = kyc.status if kyc else "not_started"
        raise KycRequired(
            "Complete identity verification to perform this financial action.",
            details={"kyc_status": status_val, "next_step": "complete_kyc"},
        )


def require_financial_eligibility(
    user,
    *,
    require_salary_account: bool = True,
    amount_minor: int = 0,
    outflow: bool = False,
) -> None:
    require_kyc_approved(user)
    if require_salary_account:
        sa = getattr(user, "salary_account", None)
        if not sa or sa.status != "active":
            raise SalaryAccountNotReady(
                "Your dedicated salary account must be active before performing this action.",
                details={"salary_account_status": sa.status if sa else "not_provisioned"},
            )
    if outflow:
        lim = settings.LIMITS["verified"]
        if amount_minor > lim["per_transfer"]:
            raise LimitExceeded(
                "Amount exceeds your per-transfer limit.",
                details={"limit_type": "per_transfer", "limit_minor": lim["per_transfer"], "amount_minor": amount_minor},
            )
        used = outflow_today_minor(user)
        if used + amount_minor > lim["daily_outflow"]:
            raise LimitExceeded(
                "Transfer would exceed your daily outflow limit.",
                details={
                    "limit_type": "daily_outflow",
                    "limit_minor": lim["daily_outflow"],
                    "used_today_minor": used,
                    "amount_minor": amount_minor,
                },
            )
