import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class FinancialTransaction(models.Model):
    """User-facing unified transaction history record backed by the double-entry ledger (FR-22, FR-23)."""

    class Type(models.TextChoices):
        SALARY_RECEIVED = "salary_received", "Salary received"
        WALLET_ALLOCATION = "wallet_allocation", "Wallet allocation"
        BENEFICIARY_TRANSFER = "beneficiary_transfer", "Beneficiary transfer"
        WALLET_TO_SALARY = "wallet_to_salary", "Wallet to salary account"
        FEE = "fee", "Fee"
        REVERSAL = "reversal", "Reversal / Refund"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"
        RETRYING = "retrying", "Retrying"
        REVERSED = "reversed", "Reversed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=40, unique=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="transactions")
    type = models.CharField(max_length=25, choices=Type.choices, db_index=True)
    status = models.CharField(max_length=15, choices=Status.choices, db_index=True)
    amount_minor = models.BigIntegerField()
    fee_minor = models.BigIntegerField(default=0)
    currency = models.CharField(max_length=3, default="NGN")

    description = models.CharField(max_length=255)
    source_label = models.CharField(max_length=150)
    destination_label = models.CharField(max_length=150)

    wallet = models.ForeignKey("wallets.Wallet", null=True, blank=True, on_delete=models.PROTECT, related_name="transactions")
    beneficiary = models.ForeignKey(
        "beneficiaries.Beneficiary", null=True, blank=True, on_delete=models.PROTECT, related_name="transactions"
    )
    split_execution = models.ForeignKey(
        "splits.SplitExecution", null=True, blank=True, on_delete=models.PROTECT, related_name="transactions"
    )
    split_rule_name = models.CharField(max_length=80, blank=True)
    salary_payment = models.ForeignKey(
        "payments.SalaryPayment", null=True, blank=True, on_delete=models.PROTECT, related_name="derived_transactions"
    )

    provider_reference = models.CharField(max_length=120, blank=True)
    failure_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["user", "type", "status"]),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(amount_minor__gt=0), name="txn_amount_positive"),
            models.CheckConstraint(condition=Q(fee_minor__gte=0), name="txn_fee_non_negative"),
        ]

    def __str__(self):
        return f"{self.reference} ({self.type}, {self.status})"
