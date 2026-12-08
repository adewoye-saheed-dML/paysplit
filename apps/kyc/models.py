import uuid

from django.conf import settings
from django.db import models


class KycStatus(models.TextChoices):
    NOT_STARTED = "not_started", "Not started"
    IN_PROGRESS = "in_progress", "In progress"
    PENDING_REVIEW = "pending_review", "Pending review"
    ACTION_REQUIRED = "action_required", "Action required"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"
    REVERIFICATION_REQUIRED = "reverification_required", "Re-verification required"


class KycVerification(models.Model):
    class IdType(models.TextChoices):
        BVN = "BVN", "BVN"
        NIN = "NIN", "NIN"

    class StageStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        PASSED = "passed", "Passed"
        FAILED = "failed", "Failed"
        PENDING_REVIEW = "pending_review", "Pending review"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="kyc")
    status = models.CharField(max_length=30, choices=KycStatus.choices, default=KycStatus.NOT_STARTED, db_index=True)
    provider = models.CharField(max_length=30, blank=True)
    country = models.CharField(max_length=2, blank=True)

    id_type = models.CharField(max_length=10, choices=IdType.choices, blank=True)
    id_number_encrypted = models.TextField(blank=True)
    id_number_last4 = models.CharField(max_length=4, blank=True)

    identity_status = models.CharField(max_length=20, choices=StageStatus.choices, default=StageStatus.PENDING)
    liveness_status = models.CharField(max_length=20, choices=StageStatus.choices, default=StageStatus.PENDING)

    provider_reference = models.CharField(max_length=120, blank=True)
    failure_reason = models.CharField(max_length=255, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"KYC({self.user_id}): {self.status}"


class KycAttempt(models.Model):
    """Audit trail of verification attempts with PII stripped."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    verification = models.ForeignKey(KycVerification, on_delete=models.CASCADE, related_name="attempt_history")
    stage = models.CharField(max_length=20)  # identity | liveness | webhook
    result = models.CharField(max_length=20)
    redacted_response = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
