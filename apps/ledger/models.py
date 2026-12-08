import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class LedgerAccount(models.Model):
    class Kind(models.TextChoices):
        ASSET = "asset", "Asset"
        LIABILITY = "liability", "Liability"
        EXPENSE = "expense", "Expense"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=80, unique=True)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="ledger_accounts"
    )
    wallet = models.OneToOneField(
        "wallets.Wallet", null=True, blank=True, on_delete=models.PROTECT, related_name="ledger_account"
    )
    currency = models.CharField(max_length=3, default="NGN")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["user", "kind"])]

    def __str__(self):
        return f"{self.code} ({self.kind})"


class JournalEntry(models.Model):
    """Immutable double-entry journal header. Corrections are always new reversal entries (FR-27)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=100, unique=True)
    kind = models.CharField(max_length=40, db_index=True)
    financial_transaction = models.ForeignKey(
        "transactions.FinancialTransaction",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="journal_entries",
    )
    memo = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise RuntimeError("JournalEntry records are immutable")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("JournalEntry records cannot be deleted")

    def __str__(self):
        return f"{self.reference} ({self.kind})"


class JournalLine(models.Model):
    """Immutable debit or credit posting against a single LedgerAccount."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    entry = models.ForeignKey(JournalEntry, related_name="lines", on_delete=models.PROTECT)
    account = models.ForeignKey(LedgerAccount, related_name="lines", on_delete=models.PROTECT)
    debit_minor = models.BigIntegerField(default=0)
    credit_minor = models.BigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(debit_minor__gt=0, credit_minor=0) | Q(credit_minor__gt=0, debit_minor=0)
                ),
                name="journal_line_one_side_positive",
            )
        ]
        indexes = [models.Index(fields=["account", "created_at"])]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise RuntimeError("JournalLine records are immutable")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("JournalLine records cannot be deleted")
