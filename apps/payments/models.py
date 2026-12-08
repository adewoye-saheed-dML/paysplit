import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class SalaryAccount(models.Model):
    """Dedicated virtual collection account provisioned per eligible user (FR-07)."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACTIVE = "active", "Active"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="salary_account")
    provider = models.CharField(max_length=30, default="paystack")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)

    provider_customer_code = models.CharField(max_length=80, blank=True, db_index=True)
    provider_account_id = models.CharField(max_length=80, blank=True)
    account_number = models.CharField(max_length=25, blank=True)
    account_name = models.CharField(max_length=150, blank=True)
    bank_name = models.CharField(max_length=120, blank=True)
    currency = models.CharField(max_length=3, default="NGN")
    failure_reason = models.CharField(max_length=255, blank=True)

    ledger_account = models.OneToOneField(
        "ledger.LedgerAccount", on_delete=models.PROTECT, related_name="salary_account"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"SalaryAccount({self.user_id}): {self.status} {self.account_number}"


class SalaryPayment(models.Model):
    """Confirmed incoming salary credit to a user's dedicated collection account (FR-07, FR-28)."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        CONFIRMED = "confirmed", "Confirmed"
        FAILED = "failed", "Failed"

    class SplitStatus(models.TextChoices):
        UNPROCESSED = "unprocessed", "Unprocessed"
        PROCESSED = "processed", "Processed"

    class Source(models.TextChoices):
        DVA = "dva", "Dedicated Virtual Account"
        ADMIN_PAYIN = "admin_payin", "Admin Test Pay-in"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="salary_payments")
    provider = models.CharField(max_length=30, default="paystack")
    provider_reference = models.CharField(max_length=120, unique=True)
    amount_minor = models.BigIntegerField()
    fee_minor = models.BigIntegerField(default=0)
    currency = models.CharField(max_length=3, default="NGN")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CONFIRMED, db_index=True)
    pay_cycle = models.CharField(max_length=7, db_index=True)  # YYYY-MM in user's timezone
    is_test = models.BooleanField(default=True)
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.DVA)

    split_status = models.CharField(
        max_length=20, choices=SplitStatus.choices, default=SplitStatus.UNPROCESSED, db_index=True
    )
    split_execution = models.ForeignKey(
        "splits.SplitExecution", null=True, blank=True, on_delete=models.PROTECT, related_name="salary_payments"
    )
    financial_transaction = models.OneToOneField(
        "transactions.FinancialTransaction",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="originating_salary_payment",
    )
    received_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-received_at"]
        constraints = [
            models.CheckConstraint(condition=Q(amount_minor__gt=0), name="salary_payment_amount_positive"),
            models.CheckConstraint(condition=Q(fee_minor__gte=0), name="salary_payment_fee_non_negative"),
        ]

    def __str__(self):
        return f"SalaryPayment({self.provider_reference}): {self.amount_minor}"


class Transfer(models.Model):
    """Outbound beneficiary payout tracked through a strict monotonic state machine (FR-28)."""

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        PENDING = "pending", "Pending"
        RETRYING = "retrying", "Retrying"
        UNKNOWN = "unknown", "Unknown"
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"
        REVERSED = "reversed", "Reversed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=64, unique=True)  # Deterministic idempotency key sent to provider
    provider = models.CharField(max_length=30, default="paystack")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="transfers")
    beneficiary = models.ForeignKey(
        "beneficiaries.Beneficiary", on_delete=models.PROTECT, related_name="transfers"
    )
    execution = models.ForeignKey(
        "splits.SplitExecution", null=True, blank=True, on_delete=models.PROTECT, related_name="transfers"
    )
    financial_transaction = models.OneToOneField(
        "transactions.FinancialTransaction", on_delete=models.PROTECT, related_name="transfer"
    )
    amount_minor = models.BigIntegerField()
    fee_minor = models.BigIntegerField(default=0)
    currency = models.CharField(max_length=3, default="NGN")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED, db_index=True)

    provider_transfer_code = models.CharField(max_length=80, blank=True)
    provider_reference = models.CharField(max_length=80, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.CharField(max_length=255, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True, db_index=True)
    finalized_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(condition=Q(amount_minor__gt=0), name="transfer_amount_positive"),
        ]

    @property
    def user_facing_status(self) -> str:
        if self.status in (self.Status.QUEUED, self.Status.PENDING, self.Status.UNKNOWN):
            return "pending"
        return self.status


class WebhookEvent(models.Model):
    """Deduplicated inbound provider webhook log."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    provider = models.CharField(max_length=30)
    dedupe_key = models.CharField(max_length=64)
    event_type = models.CharField(max_length=80, db_index=True)
    payload = models.JSONField(default=dict)
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    error = models.TextField(blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["provider", "dedupe_key"], name="uniq_webhook_provider_dedupe")]
        ordering = ["-received_at"]


class ReconciliationIssue(models.Model):
    """Surfaced discrepancies between internal ledger/state and provider record of truth (Scope §5)."""

    class Kind(models.TextChoices):
        MISSING_LOCALLY = "missing_locally", "Missing locally"
        MISSING_AT_PROVIDER = "missing_at_provider", "Missing at provider"
        AMOUNT_MISMATCH = "amount_mismatch", "Amount mismatch"
        STATUS_MISMATCH = "status_mismatch", "Status mismatch"
        LEDGER_IMBALANCE = "ledger_imbalance", "Ledger imbalance"
        NEGATIVE_BALANCE = "negative_balance", "Negative balance"
        IN_FLIGHT_MISMATCH = "in_flight_mismatch", "Transfers in-flight mismatch"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=40, choices=Kind.choices, db_index=True)
    reference = models.CharField(max_length=120)
    details = models.JSONField(default=dict)
    detected_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True, db_index=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    resolution_note = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["kind", "reference"], name="uniq_recon_kind_ref")]
        ordering = ["-detected_at"]
