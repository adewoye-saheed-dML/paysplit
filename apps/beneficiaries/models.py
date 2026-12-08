import uuid

from django.conf import settings
from django.db import models


class BeneficiaryCategory(models.TextChoices):
    FAMILY = "family", "Family"
    PERSONAL = "personal", "Personal"
    RENT = "rent", "Rent"
    UTILITIES = "utilities", "Utilities"
    EDUCATION = "education", "Education"
    BILLS = "bills", "Bills"
    OTHER = "other", "Other"


class Beneficiary(models.Model):
    """External payment recipient (FR-12, FR-13). Account number encrypted at rest & masked in APIs."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="beneficiaries")
    name = models.CharField(max_length=100)
    category = models.CharField(max_length=20, choices=BeneficiaryCategory.choices)

    bank_code = models.CharField(max_length=20)
    bank_name = models.CharField(max_length=120)
    account_number_encrypted = models.TextField()
    account_number_last4 = models.CharField(max_length=4)
    account_name = models.CharField(max_length=150)
    narration = models.CharField(max_length=100, blank=True)

    provider = models.CharField(max_length=30, default="paystack")
    provider_recipient_code = models.CharField(max_length=80)

    is_archived = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({self.bank_name} ****{self.account_number_last4})"
