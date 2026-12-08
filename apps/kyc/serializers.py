import re

from rest_framework import serializers

from apps.core.crypto import mask
from apps.kyc.models import KycVerification
from apps.kyc.services import next_step_for_kyc


class KycStatusSerializer(serializers.ModelSerializer):
    id_number_masked = serializers.SerializerMethodField()
    next_step = serializers.SerializerMethodField()

    class Meta:
        model = KycVerification
        fields = [
            "status",
            "provider",
            "country",
            "id_type",
            "id_number_masked",
            "identity_status",
            "liveness_status",
            "failure_reason",
            "next_step",
            "approved_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_id_number_masked(self, obj) -> str:
        return mask(obj.id_number_last4) if obj.id_number_last4 else ""

    def get_next_step(self, obj) -> str | None:
        return next_step_for_kyc(obj)


class SubmitIdentitySerializer(serializers.Serializer):
    id_type = serializers.ChoiceField(choices=KycVerification.IdType.choices)
    id_number = serializers.CharField(max_length=20)

    def validate_id_number(self, value):
        cleaned = value.strip()
        if not re.fullmatch(r"\d{11}", cleaned):
            raise serializers.ValidationError("BVN and NIN must be exactly 11 digits.")
        return cleaned


class SubmitLivenessSerializer(serializers.Serializer):
    selfie_image = serializers.CharField(help_text="Base64-encoded JPEG/PNG selfie image.")

    def validate_selfie_image(self, value):
        cleaned = value.strip()
        if len(cleaned) < 20:
            raise serializers.ValidationError("Provide a valid base64-encoded selfie image.")
        return cleaned
