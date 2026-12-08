import uuid

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q


class SplitRule(models.Model):
    """User-configured salary allocation instruction (FR-14..FR-17). Max one active/draft/paused rule per destination."""

    class DestinationType(models.TextChoices):
        WALLET = "wallet", "Wallet"
        BENEFICIARY = "beneficiary", "Beneficiary"

    class Method(models.TextChoices):
        FIXED = "fixed", "Fixed amount"
        PERCENTAGE = "percentage", "Percentage"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="split_rules")
    name = models.CharField(max_length=80)
    destination_type = models.CharField(max_length=15, choices=DestinationType.choices)
    wallet = models.ForeignKey(
        "wallets.Wallet", null=True, blank=True, on_delete=models.PROTECT, related_name="split_rules"
    )
    beneficiary = models.ForeignKey(
        "beneficiaries.Beneficiary", null=True, blank=True, on_delete=models.PROTECT, related_name="split_rules"
    )

    method = models.CharField(max_length=15, choices=Method.choices)
    fixed_amount_minor = models.BigIntegerField(null=True, blank=True)
    percentage_bps = models.PositiveIntegerField(null=True, blank=True)  # 1..10000 (1000 = 10%)
    priority = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(10)])
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.DRAFT, db_index=True)
    is_deleted = models.BooleanField(default=False, db_index=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["priority", "created_at"]
        constraints = [
            models.CheckConstraint(
                name="split_rule_one_destination",
                condition=(
                    Q(destination_type="wallet", wallet__isnull=False, beneficiary__isnull=True)
                    | Q(destination_type="beneficiary", beneficiary__isnull=False, wallet__isnull=True)
                ),
            ),
            models.CheckConstraint(
                name="split_rule_one_method_value",
                condition=(
                    Q(method="fixed", fixed_amount_minor__gt=0, percentage_bps__isnull=True)
                    | Q(
                        method="percentage",
                        percentage_bps__gte=1,
                        percentage_bps__lte=10000,
                        fixed_amount_minor__isnull=True,
                    )
                ),
            ),
            models.UniqueConstraint(
                fields=["wallet"],
                condition=Q(is_deleted=False, wallet__isnull=False),
                name="one_rule_per_wallet",
            ),
            models.UniqueConstraint(
                fields=["beneficiary"],
                condition=Q(is_deleted=False, beneficiary__isnull=False),
                name="one_rule_per_beneficiary",
            ),
        ]

    def __str__(self):
        return f"Rule({self.name}, P{self.priority}, {self.status})"


class SplitExecution(models.Model):
    """Distinct record of a single salary split run (FR-18, FR-19, FR-20)."""

    class Trigger(models.TextChoices):
        AUTO = "auto", "Automatic"
        MANUAL = "manual", "Manual Run Now"
        ADMIN_PAYIN = "admin_payin", "Admin Test Pay-in"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCESSFUL = "successful", "Successful"
        PARTIALLY_COMPLETED = "partially_completed", "Partially Completed"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=40, unique=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="split_executions")
    trigger = models.CharField(max_length=20, choices=Trigger.choices, db_index=True)
    pay_cycle = models.CharField(max_length=7, db_index=True)
    currency = models.CharField(max_length=3, default="NGN")

    base_amount_minor = models.BigIntegerField()
    total_wallets_minor = models.BigIntegerField(default=0)
    total_beneficiaries_minor = models.BigIntegerField(default=0)
    remaining_minor = models.BigIntegerField(default=0)
    status = models.CharField(max_length=25, choices=Status.choices, default=Status.PENDING, db_index=True)

    idempotency_key = models.CharField(max_length=120, null=True, blank=True)
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "pay_cycle"],
                condition=Q(trigger="auto"),
                name="one_auto_execution_per_cycle",
            ),
            models.UniqueConstraint(
                fields=["user", "idempotency_key"],
                condition=Q(idempotency_key__isnull=False),
                name="uniq_execution_user_idem_key",
            ),
        ]

    def __str__(self):
        return f"{self.reference} ({self.status})"


class SplitAllocation(models.Model):
    """Per-rule execution breakdown with immutable snapshots (FR-20)."""

    class Status(models.TextChoices):
        SUCCESSFUL = "successful", "Successful"
        PENDING = "pending", "Pending"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Skipped"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    execution = models.ForeignKey(SplitExecution, related_name="allocations", on_delete=models.PROTECT)
    rule = models.ForeignKey(SplitRule, null=True, blank=True, on_delete=models.SET_NULL, related_name="allocations")

    # Immutable snapshots so historical records remain intact after edits/deletes
    rule_name = models.CharField(max_length=80)
    priority = models.PositiveSmallIntegerField()
    method = models.CharField(max_length=15)
    allocation_value = models.BigIntegerField()  # kobo for fixed, bps for percentage
    destination_type = models.CharField(max_length=15)
    destination_label = models.CharField(max_length=150)

    wallet = models.ForeignKey("wallets.Wallet", null=True, blank=True, on_delete=models.PROTECT)
    beneficiary = models.ForeignKey("beneficiaries.Beneficiary", null=True, blank=True, on_delete=models.PROTECT)

    requested_minor = models.BigIntegerField()
    allocated_minor = models.BigIntegerField(default=0)
    available_before_minor = models.BigIntegerField()
    status = models.CharField(max_length=15, choices=Status.choices)
    skip_reason = models.CharField(max_length=40, blank=True)
    failure_reason = models.CharField(max_length=255, blank=True)

    financial_transaction = models.ForeignKey(
        "transactions.FinancialTransaction", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["priority", "created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["execution", "rule"],
                condition=Q(rule__isnull=False),
                name="uniq_allocation_execution_rule",
            )
        ]
