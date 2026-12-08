"""Notification creation, deduplication, email outbox dispatch, and scheduled alerts (FR-24)."""
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.services import next_expected_salary_date
from apps.core.logging import _scrub
from apps.core.money import format_minor
from apps.notifications.email import send_templated_email
from apps.notifications.models import Notification, NotificationPreference

OPTIONAL_PREF_MAP = {
    "salary_received": "email_salary_received",
    "monthly_summary": "email_split_summary",
    "upcoming_split": "email_upcoming_split",
}


def get_preferences(user: User) -> NotificationPreference:
    pref, _ = NotificationPreference.objects.get_or_create(user=user)
    return pref


def _should_send_email(user: User, notif_type: str, mandatory: bool) -> bool:
    if mandatory:
        return True
    field = OPTIONAL_PREF_MAP.get(notif_type)
    if not field:
        return True
    pref = get_preferences(user)
    return bool(getattr(pref, field, True))


def _deliver_notification_email(notification_id) -> None:
    notif = Notification.objects.select_related("user").filter(id=notification_id).first()
    if not notif or notif.email_status not in (Notification.EmailStatus.QUEUED, Notification.EmailStatus.FAILED):
        return
    if not notif.email_template:
        return
    ok = send_templated_email(
        to=notif.user.email,
        template=notif.email_template,
        subject=notif.email_subject or notif.title,
        context=notif.email_context,
    )
    notif.email_attempts += 1
    notif.email_status = Notification.EmailStatus.SENT if ok else Notification.EmailStatus.FAILED
    notif.save(update_fields=["email_attempts", "email_status"])


def notify(
    *,
    user: User,
    notif_type: str,
    title: str,
    body: str,
    dedupe_key: str,
    data: dict | None = None,
    email_template: str = "",
    email_subject: str = "",
    email_context: dict | None = None,
    mandatory: bool = True,
) -> Notification:
    """Create a deduplicated in-app notification and optionally dispatch a transactional email."""
    safe_data = _scrub(data or {})
    safe_ctx = _scrub(email_context or {})

    if email_template:
        will_email = _should_send_email(user, notif_type, mandatory)
        email_status = Notification.EmailStatus.QUEUED if will_email else Notification.EmailStatus.SKIPPED
    else:
        email_status = Notification.EmailStatus.NONE

    try:
        with transaction.atomic():
            notif, created = Notification.objects.get_or_create(
                dedupe_key=dedupe_key[:180],
                defaults={
                    "user": user,
                    "type": notif_type,
                    "title": title[:140],
                    "body": body,
                    "data": safe_data,
                    "email_status": email_status,
                    "email_template": email_template,
                    "email_subject": (email_subject or title)[:160],
                    "email_context": safe_ctx,
                },
            )
    except IntegrityError:
        return Notification.objects.get(dedupe_key=dedupe_key[:180])

    if created and notif.email_status == Notification.EmailStatus.QUEUED:
        transaction.on_commit(lambda nid=notif.id: _deliver_notification_email(nid))
    return notif


def retry_failed_emails(max_attempts: int = 5) -> int:
    count = 0
    qs = Notification.objects.filter(
        email_status__in=[Notification.EmailStatus.QUEUED, Notification.EmailStatus.FAILED],
        email_attempts__lt=max_attempts,
    ).exclude(email_template="")[:50]
    for notif in qs:
        _deliver_notification_email(notif.id)
        count += 1
    return count


def send_upcoming_split_reminders() -> int:
    """Send reminder one day before user's expected salary date (Scope §6)."""
    sent = 0
    now = timezone.now()
    users = User.objects.filter(
        role=User.Role.CUSTOMER,
        is_active=True,
        email_verified_at__isnull=False,
        expected_salary_day__isnull=False,
    )
    for user in users:
        tz = ZoneInfo(user.timezone or settings.TIME_ZONE)
        local_today = now.astimezone(tz).date()
        nxt = next_expected_salary_date(user.expected_salary_day, today=local_today)
        if nxt and nxt == local_today + timedelta(days=1):
            notify(
                user=user,
                notif_type="upcoming_split",
                title="Upcoming expected salary & split",
                body=f"Your expected salary date is tomorrow ({nxt.isoformat()}). Your active split rules will execute once salary is confirmed.",
                dedupe_key=f"upcoming_split:{user.id}:{nxt.isoformat()}",
                data={"expected_date": nxt.isoformat()},
                email_template="upcoming_split",
                email_subject="Upcoming expected salary split",
                email_context={"first_name": user.first_name, "expected_date": nxt.isoformat()},
                mandatory=False,
            )
            sent += 1
    return sent


def send_monthly_split_summaries() -> int:
    """On the 1st of the month in the user's timezone, email last month's split summary (FR-24)."""
    from apps.splits.models import SplitExecution

    sent = 0
    now = timezone.now()
    users = User.objects.filter(role=User.Role.CUSTOMER, is_active=True, email_verified_at__isnull=False)
    for user in users:
        tz = ZoneInfo(user.timezone or settings.TIME_ZONE)
        local_today = now.astimezone(tz).date()
        if local_today.day != 1:
            continue
        prev_month_last = local_today - timedelta(days=1)
        prev_cycle = prev_month_last.strftime("%Y-%m")
        execs = SplitExecution.objects.filter(user=user, pay_cycle=prev_cycle)
        if not execs.exists():
            continue
        agg = execs.aggregate(
            salary=Coalesce(Sum("base_amount_minor"), 0),
            wallets=Coalesce(Sum("total_wallets_minor"), 0),
            beneficiaries=Coalesce(Sum("total_beneficiaries_minor"), 0),
            remaining=Coalesce(Sum("remaining_minor"), 0),
        )
        notify(
            user=user,
            notif_type="monthly_summary",
            title=f"Monthly split summary for {prev_cycle}",
            body=(
                f"Salary split: {format_minor(agg['salary'])}. "
                f"Wallets: {format_minor(agg['wallets'])}. "
                f"Beneficiaries: {format_minor(agg['beneficiaries'])}. "
                f"Remaining: {format_minor(agg['remaining'])}."
            ),
            dedupe_key=f"monthly_summary:{user.id}:{prev_cycle}",
            data={"pay_cycle": prev_cycle},
            email_template="monthly_summary",
            email_subject=f"Your PaySplit monthly summary ({prev_cycle})",
            email_context={
                "first_name": user.first_name,
                "pay_cycle": prev_cycle,
                "salary_formatted": format_minor(agg["salary"]),
                "wallets_formatted": format_minor(agg["wallets"]),
                "beneficiaries_formatted": format_minor(agg["beneficiaries"]),
                "remaining_formatted": format_minor(agg["remaining"]),
                "executions_count": execs.count(),
            },
            mandatory=False,
        )
        sent += 1
    return sent
