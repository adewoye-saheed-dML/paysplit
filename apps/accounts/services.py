"""Account & authentication services (FR-01, FR-02, FR-03, FR-08, FR-25)."""
import calendar
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import authenticate
from django.db import transaction
from django.utils import timezone
from rest_framework import exceptions
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import OneTimeToken, User
from apps.audit.services import audit
from apps.core.crypto import mask
from apps.core.exceptions import Conflict, EmailNotVerified
from apps.notifications.email import send_templated_email


def next_expected_salary_date(day: int | None, today: date | None = None) -> date | None:
    """Compute next expected salary date clamped to month end (FR-08).

    Informational only — never triggers a financial transaction or split.
    """
    if not day:
        return None
    today = today or timezone.localdate()

    def clamp(year: int, month: int) -> date:
        last_day = calendar.monthrange(year, month)[1]
        return date(year, month, min(day, last_day))

    candidate = clamp(today.year, today.month)
    if candidate < today:
        year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        candidate = clamp(year, month)
    return candidate


def current_pay_cycle(user: User, when=None) -> str:
    tz = ZoneInfo(user.timezone or settings.TIME_ZONE)
    dt = (when or timezone.now()).astimezone(tz)
    return dt.strftime("%Y-%m")


def blacklist_all_user_tokens(user: User) -> None:
    for token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=token)


def register_customer(*, first_name: str, last_name: str, email: str, password: str, request=None) -> User | None:
    """Register a new customer. Handles duplicate email safely without leaking existence (FR-01)."""
    normalized = email.strip().lower()
    existing = User.objects.filter(email=normalized).first()
    if existing:
        if not existing.is_email_verified and existing.role == User.Role.CUSTOMER:
            raw = OneTimeToken.issue(
                existing,
                OneTimeToken.Purpose.VERIFY_EMAIL,
                timedelta(hours=settings.EMAIL_VERIFICATION_TTL_HOURS),
            )
            transaction.on_commit(
                lambda: send_templated_email(
                    to=existing.email,
                    template="verify_email",
                    subject="Verify your PaySplit email",
                    context={
                        "first_name": existing.first_name,
                        "token": raw,
                        "ttl_hours": settings.EMAIL_VERIFICATION_TTL_HOURS,
                    },
                )
            )
        audit("auth.register_duplicate", actor=existing, target=existing, request=request)
        return None

    with transaction.atomic():
        user = User.objects.create_user(
            email=normalized,
            password=password,
            first_name=first_name.strip(),
            last_name=last_name.strip(),
            role=User.Role.CUSTOMER,
        )
        # Create default notification preferences and salary ledger account lazily/upfront
        from apps.notifications.models import NotificationPreference

        NotificationPreference.objects.get_or_create(user=user)
        raw = OneTimeToken.issue(
            user,
            OneTimeToken.Purpose.VERIFY_EMAIL,
            timedelta(hours=settings.EMAIL_VERIFICATION_TTL_HOURS),
        )
        audit("auth.register", actor=user, target=user, request=request)
        transaction.on_commit(
            lambda: send_templated_email(
                to=user.email,
                template="verify_email",
                subject="Verify your PaySplit email",
                context={
                    "first_name": user.first_name,
                    "token": raw,
                    "ttl_hours": settings.EMAIL_VERIFICATION_TTL_HOURS,
                },
            )
        )
    return user


def verify_email_token(*, token: str, request=None) -> User:
    with transaction.atomic():
        user = OneTimeToken.consume(token, OneTimeToken.Purpose.VERIFY_EMAIL)
        if not user:
            raise exceptions.ValidationError({"token": "Verification token is invalid or expired."})
        if not user.email_verified_at:
            user.email_verified_at = timezone.now()
            user.save(update_fields=["email_verified_at", "updated_at"])
        audit("auth.email_verified", actor=user, target=user, request=request)
        transaction.on_commit(
            lambda: send_templated_email(
                to=user.email,
                template="welcome",
                subject="Welcome to PaySplit",
                context={"first_name": user.first_name},
            )
        )
    return user


def resend_verification_email(*, email: str, request=None) -> None:
    user = User.objects.filter(email=email.strip().lower(), role=User.Role.CUSTOMER, is_active=True).first()
    if not user or user.is_email_verified:
        return
    raw = OneTimeToken.issue(
        user,
        OneTimeToken.Purpose.VERIFY_EMAIL,
        timedelta(hours=settings.EMAIL_VERIFICATION_TTL_HOURS),
    )
    audit("auth.verification_resent", actor=user, target=user, request=request)
    send_templated_email(
        to=user.email,
        template="verify_email",
        subject="Verify your PaySplit email",
        context={
            "first_name": user.first_name,
            "token": raw,
            "ttl_hours": settings.EMAIL_VERIFICATION_TTL_HOURS,
        },
    )


def login_user(*, email: str, password: str, expected_role: str, request=None) -> dict:
    normalized = email.strip().lower()
    user = authenticate(request=request, email=normalized, password=password)
    if not user or not user.is_active or user.role != expected_role:
        audit(
            "auth.login_failed",
            metadata={"email": normalized, "expected_role": expected_role},
            request=request,
        )
        raise exceptions.AuthenticationFailed("Invalid email or password.")

    if expected_role == User.Role.CUSTOMER and not user.is_email_verified:
        raise EmailNotVerified("Verify your email address before signing in.")

    refresh = RefreshToken.for_user(user)
    user.last_login = timezone.now()
    user.save(update_fields=["last_login"])

    action = "admin.login" if expected_role == User.Role.ADMIN else "auth.login"
    audit(action, actor=user, target=user, request=request)

    from apps.notifications.services import notify

    ip = (
        request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip()
        or request.META.get("REMOTE_ADDR", "unknown")
        if request
        else "unknown"
    )
    ua = request.META.get("HTTP_USER_AGENT", "unknown")[:120] if request else "unknown"
    notify(
        user=user,
        notif_type="new_login",
        title="New sign-in to your PaySplit account",
        body=f"Signed in from IP {ip}.",
        dedupe_key=f"login:{user.id}:{refresh['jti']}",
        email_template="new_login",
        email_subject="New sign-in to your PaySplit account",
        email_context={
            "first_name": user.first_name,
            "when": timezone.now().isoformat(),
            "ip": ip,
            "user_agent": ua,
        },
        mandatory=True,
    )
    return {"access": str(refresh.access_token), "refresh": str(refresh), "user": user}


def request_password_reset(*, email: str, role: str, request=None) -> None:
    user = User.objects.filter(email=email.strip().lower(), role=role, is_active=True).first()
    if not user:
        return
    raw = OneTimeToken.issue(
        user,
        OneTimeToken.Purpose.RESET_PASSWORD,
        timedelta(minutes=settings.PASSWORD_RESET_TTL_MINUTES),
    )
    audit("auth.password_reset_requested", actor=user, target=user, request=request)
    send_templated_email(
        to=user.email,
        template="password_reset",
        subject="Reset your PaySplit password",
        context={
            "first_name": user.first_name,
            "token": raw,
            "ttl_minutes": settings.PASSWORD_RESET_TTL_MINUTES,
            "is_admin": role == User.Role.ADMIN,
        },
    )


def reset_password(*, token: str, new_password: str, expected_role: str | None = None, request=None) -> User:
    with transaction.atomic():
        user = OneTimeToken.consume(token, OneTimeToken.Purpose.RESET_PASSWORD)
        if not user or (expected_role and user.role != expected_role):
            raise exceptions.ValidationError({"token": "Reset token is invalid or expired."})
        user.set_password(new_password)
        user.save(update_fields=["password", "updated_at"])
        blacklist_all_user_tokens(user)
        audit("auth.password_reset", actor=user, target=user, request=request)
        transaction.on_commit(
            lambda: send_templated_email(
                to=user.email,
                template="password_changed",
                subject="Your PaySplit password was changed",
                context={"first_name": user.first_name},
            )
        )
    return user


def change_password(*, user: User, current_password: str, new_password: str, request=None) -> None:
    if not user.check_password(current_password):
        raise exceptions.ValidationError({"current_password": "Current password is incorrect."})
    with transaction.atomic():
        user.set_password(new_password)
        user.save(update_fields=["password", "updated_at"])
        blacklist_all_user_tokens(user)
        action = "admin.password_changed" if user.role == User.Role.ADMIN else "auth.password_changed"
        audit(action, actor=user, target=user, request=request)
        transaction.on_commit(
            lambda: send_templated_email(
                to=user.email,
                template="password_changed",
                subject="Your PaySplit password was changed",
                context={"first_name": user.first_name},
            )
        )


def onboarding_status(user: User) -> dict:
    kyc = getattr(user, "kyc", None)
    sa = getattr(user, "salary_account", None)
    kyc_status = kyc.status if kyc else "not_started"
    sa_status = sa.status if sa else "not_provisioned"

    if not user.is_email_verified:
        next_step = "verify_email"
    elif not user.profile_complete:
        next_step = "complete_profile"
    elif kyc_status != "approved":
        if kyc and kyc.identity_status == "passed" and kyc.liveness_status != "passed":
            next_step = "complete_liveness"
        else:
            next_step = "complete_kyc"
    elif sa_status != "active":
        next_step = "provision_salary_account"
    elif not user.expected_salary_day:
        next_step = "set_expected_salary_date"
    else:
        next_step = None

    return {
        "email_verified": user.is_email_verified,
        "profile_complete": user.profile_complete,
        "kyc_status": kyc_status,
        "salary_account_status": sa_status,
        "expected_salary_day_set": user.expected_salary_day is not None,
        "financial_actions_unlocked": kyc_status == "approved" and sa_status == "active",
        "next_step": next_step,
    }


def export_user_data(user: User) -> dict:
    """User data export (Scope §6 privacy) with sensitive IDs/account numbers masked."""
    from apps.beneficiaries.models import Beneficiary
    from apps.ledger.services import get_wallet_balance
    from apps.splits.models import SplitExecution, SplitRule
    from apps.transactions.models import FinancialTransaction
    from apps.wallets.models import Wallet

    kyc = getattr(user, "kyc", None)
    sa = getattr(user, "salary_account", None)

    return {
        "exported_at": timezone.now().isoformat(),
        "user": {
            "id": str(user.id),
            "email": user.email,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "country": user.country,
            "phone": user.phone,
            "timezone": user.timezone,
            "expected_salary_day": user.expected_salary_day,
            "created_at": user.created_at.isoformat(),
        },
        "kyc": {
            "status": kyc.status if kyc else "not_started",
            "id_type": kyc.id_type if kyc else "",
            "id_number_masked": mask(kyc.id_number_last4) if kyc and kyc.id_number_last4 else "",
        },
        "salary_account": (
            {
                "status": sa.status,
                "bank_name": sa.bank_name,
                "account_name": sa.account_name,
                "account_number": sa.account_number,
            }
            if sa
            else None
        ),
        "wallets": [
            {
                "id": str(w.id),
                "name": w.name,
                "category": w.category,
                "balance_minor": get_wallet_balance(w),
                "target_amount_minor": w.target_amount_minor,
                "currency": w.currency,
                "is_archived": w.is_archived,
            }
            for w in Wallet.objects.filter(user=user)
        ],
        "beneficiaries": [
            {
                "id": str(b.id),
                "name": b.name,
                "category": b.category,
                "bank_name": b.bank_name,
                "account_name": b.account_name,
                "account_number_masked": mask(b.account_number_last4),
                "is_archived": b.is_archived,
            }
            for b in Beneficiary.objects.filter(user=user)
        ],
        "split_rules": [
            {
                "id": str(r.id),
                "name": r.name,
                "destination_type": r.destination_type,
                "method": r.method,
                "fixed_amount_minor": r.fixed_amount_minor,
                "percentage_bps": r.percentage_bps,
                "priority": r.priority,
                "status": r.status,
            }
            for r in SplitRule.objects.filter(user=user, is_deleted=False)
        ],
        "split_executions": [
            {
                "reference": e.reference,
                "trigger": e.trigger,
                "pay_cycle": e.pay_cycle,
                "base_amount_minor": e.base_amount_minor,
                "status": e.status,
                "created_at": e.created_at.isoformat(),
            }
            for e in SplitExecution.objects.filter(user=user)
        ],
        "transactions": [
            {
                "reference": t.reference,
                "type": t.type,
                "status": t.status,
                "amount_minor": t.amount_minor,
                "currency": t.currency,
                "description": t.description,
                "created_at": t.created_at.isoformat(),
            }
            for t in FinancialTransaction.objects.filter(user=user)
        ],
    }


def close_customer_account(*, user: User, password: str, request=None) -> None:
    """Soft-close account while preserving financial records (FR-25). Blocks if balances/pending txns exist."""
    if not user.check_password(password):
        raise exceptions.ValidationError({"password": "Password is incorrect."})

    from apps.ledger.services import get_user_salary_balance, get_wallet_balance
    from apps.transactions.models import FinancialTransaction
    from apps.wallets.models import Wallet

    if get_user_salary_balance(user) > 0:
        raise Conflict("Cannot close account while your salary account has a non-zero balance.", code="balance_non_zero")
    for w in Wallet.objects.filter(user=user, is_archived=False):
        if get_wallet_balance(w) > 0:
            raise Conflict("Cannot close account while a wallet has a non-zero balance.", code="balance_non_zero")
    if FinancialTransaction.objects.filter(user=user, status__in=["pending", "retrying"]).exists():
        raise Conflict("Cannot close account while transactions are pending.", code="pending_transactions")

    with transaction.atomic():
        user.is_active = False
        user.save(update_fields=["is_active", "updated_at"])
        blacklist_all_user_tokens(user)
        audit("account.closed", actor=user, target=user, request=request)
