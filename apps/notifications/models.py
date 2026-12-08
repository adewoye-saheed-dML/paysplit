import uuid

from django.conf import settings
from django.db import models


class Notification(models.Model):
    class EmailStatus(models.TextChoices):
        NONE = "none", "None"
        QUEUED = "queued", "Queued"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Skipped"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    type = models.CharField(max_length=50, db_index=True)
    title = models.CharField(max_length=140)
    body = models.TextField()
    data = models.JSONField(default=dict, blank=True)
    dedupe_key = models.CharField(max_length=180, unique=True)
    read_at = models.DateTimeField(null=True, blank=True)

    # Transactional email outbox state
    email_status = models.CharField(max_length=12, choices=EmailStatus.choices, default=EmailStatus.NONE)
    email_template = models.CharField(max_length=60, blank=True)
    email_subject = models.CharField(max_length=160, blank=True)
    email_context = models.JSONField(default=dict, blank=True)
    email_attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "read_at"]), models.Index(fields=["email_status"])]

    def __str__(self):
        return f"{self.type} -> {self.user_id}"


class NotificationPreference(models.Model):
    """Optional notification preferences (FR-24). Security/compliance/failure alerts are always mandatory."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notification_preference"
    )
    email_salary_received = models.BooleanField(default=True)
    email_split_summary = models.BooleanField(default=True)
    email_upcoming_split = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)
