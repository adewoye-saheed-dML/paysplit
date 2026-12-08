import re

from rest_framework import serializers

from apps.beneficiaries.models import Beneficiary, BeneficiaryCategory
from apps.core.crypto import mask
from apps.wallets.serializers import LinkedRuleSummarySerializer


class BeneficiarySerializer(serializers.ModelSerializer):
    account_number_masked = serializers.SerializerMethodField()
    split_rule = serializers.SerializerMethodField()

    class Meta:
        model = Beneficiary
        fields = [
            "id",
            "name",
            "category",
            "bank_code",
            "bank_name",
            "account_number_masked",
            "account_name",
            "narration",
            "split_rule",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_account_number_masked(self, obj) -> str:
        return mask(obj.account_number_last4)

    def get_split_rule(self, obj) -> dict | None:
        from apps.splits.models import SplitRule

        rule = SplitRule.objects.filter(beneficiary=obj, is_deleted=False).first()
        return LinkedRuleSummarySerializer(rule).data if rule else None


class BankSerializer(serializers.Serializer):
    name = serializers.CharField()
    code = serializers.CharField()
    slug = serializers.CharField()
    active = serializers.BooleanField()


class ResolveBankAccountSerializer(serializers.Serializer):
    bank_code = serializers.CharField(max_length=20)
    account_number = serializers.CharField(max_length=10)

    def validate_account_number(self, value):
        cleaned = value.strip()
        if not re.fullmatch(r"\d{10}", cleaned):
            raise serializers.ValidationError("Account number must be a 10-digit NUBAN.")
        return cleaned


class CreateBeneficiarySerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    category = serializers.ChoiceField(choices=BeneficiaryCategory.choices)
    bank_code = serializers.CharField(max_length=20)
    bank_name = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    account_number = serializers.CharField(max_length=10)
    narration = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")

    def validate_account_number(self, value):
        cleaned = value.strip()
        if not re.fullmatch(r"\d{10}", cleaned):
            raise serializers.ValidationError("Account number must be a 10-digit NUBAN.")
        return cleaned


class UpdateBeneficiarySerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100, required=False)
    category = serializers.ChoiceField(choices=BeneficiaryCategory.choices, required=False)
    bank_code = serializers.CharField(max_length=20, required=False)
    bank_name = serializers.CharField(max_length=120, required=False, allow_blank=True)
    account_number = serializers.CharField(max_length=10, required=False)
    narration = serializers.CharField(max_length=100, required=False, allow_blank=True)

    def validate_account_number(self, value):
        cleaned = value.strip()
        if not re.fullmatch(r"\d{10}", cleaned):
            raise serializers.ValidationError("Account number must be a 10-digit NUBAN.")
        return cleaned
