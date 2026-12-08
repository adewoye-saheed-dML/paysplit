import uuid

from django.conf import settings
from django.db import models


class AdminPayinRun(models.Model):
    """Audit record of an admin-initiated test salary pay-in run (FR-32)."""

    class Status(models.TextChoices):
        AWAITING_PAYMENT = "awaiting_payment", "Awaiting provider confirmation"
        CONFIRMED = "confirmed", "Pay-in confirmed"
        SPLIT_COMPLETED = "split_completed", "Split completed"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    admin = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="initiated_payin_runs")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="admin_payin_runs")
    amount_minor = models.BigIntegerField()
    currency = models.CharField(max_length=3, default="NGN")
    idempotency_key = models.CharField(max_length=120, unique=True)
    status = models.CharField(max_length=25, choices=Status.choices, default=Status.AWAITING_PAYMENT, db_index=True)

    provider = models.CharField(max_length=30, default="paystack")
    provider_reference = models.CharField(max_length=120, blank=True)
    checkout_url = models.URLField(max_length=500, blank=True)
    salary_payment = models.OneToOneField(
        "payments.SalaryPayment", null=True, blank=True, on_delete=models.PROTECT, related_name="admin_payin_run"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
