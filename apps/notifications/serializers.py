from rest_framework import serializers

from apps.notifications.models import Notification, NotificationPreference


class NotificationSerializer(serializers.ModelSerializer):
    is_read = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = ["id", "type", "title", "body", "data", "is_read", "read_at", "created_at"]
        read_only_fields = fields

    def get_is_read(self, obj) -> bool:
        return obj.read_at is not None


class NotificationPreferenceSerializer(serializers.ModelSerializer):
    mandatory_notifications = serializers.SerializerMethodField()

    class Meta:
        model = NotificationPreference
        fields = [
            "email_salary_received",
            "email_split_summary",
            "email_upcoming_split",
            "mandatory_notifications",
            "updated_at",
        ]
        read_only_fields = ["mandatory_notifications", "updated_at"]

    def get_mandatory_notifications(self, obj) -> list[str]:
        return [
            "welcome_and_email_verification",
            "verification_result",
            "disbursement_receipt",
            "failed_transfer_alert",
            "security_and_login_alerts",
        ]
