import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class WalletCategory(models.TextChoices):
    SAVINGS = "savings", "Savings"
    EMERGENCY = "emergency", "Emergency"
    RENT = "rent", "Rent"
    BILLS = "bills", "Bills"
    EDUCATION = "education", "Education"
    TRAVEL = "travel", "Travel"
    INVESTMENT = "investment", "Investment"
    OTHER = "other", "Other"


class Wallet(models.Model):
    """Purpose-based internal PaySplit wallet backed by a ledger sub-account (FR-09, FR-10)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="wallets")
    name = models.CharField(max_length=80)
    category = models.CharField(max_length=20, choices=WalletCategory.choices)
    target_amount_minor = models.BigIntegerField(null=True, blank=True)  # Informational only (FR-10)
    description = models.CharField(max_length=255, blank=True)
    currency = models.CharField(max_length=3, default="NGN")
    is_archived = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(target_amount_minor__isnull=True) | Q(target_amount_minor__gt=0),
                name="wallet_target_positive_or_null",
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.category})"
