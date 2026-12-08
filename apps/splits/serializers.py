from rest_framework import serializers

from apps.core.crypto import mask
from apps.splits.models import SplitAllocation, SplitExecution, SplitRule


class SplitRuleSerializer(serializers.ModelSerializer):
    destination_id = serializers.SerializerMethodField()
    destination_label = serializers.SerializerMethodField()
    destination_category = serializers.SerializerMethodField()
    is_operational = serializers.SerializerMethodField()
    operational_note = serializers.SerializerMethodField()

    class Meta:
        model = SplitRule
        fields = [
            "id",
            "name",
            "destination_type",
            "destination_id",
            "destination_label",
            "destination_category",
            "method",
            "fixed_amount_minor",
            "percentage_bps",
            "priority",
            "status",
            "is_operational",
            "operational_note",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_destination_id(self, obj) -> str | None:
        if obj.wallet_id:
            return str(obj.wallet_id)
        if obj.beneficiary_id:
            return str(obj.beneficiary_id)
        return None

    def get_destination_label(self, obj) -> str:
        if obj.wallet:
            return obj.wallet.name
        if obj.beneficiary:
            return f"{obj.beneficiary.name} ({obj.beneficiary.bank_name} {mask(obj.beneficiary.account_number_last4)})"
        return ""

    def get_destination_category(self, obj) -> str:
        if obj.wallet:
            return obj.wallet.category
        if obj.beneficiary:
            return obj.beneficiary.category
        return ""

    def get_is_operational(self, obj) -> bool:
        if obj.status != SplitRule.Status.ACTIVE:
            return False
        kyc = getattr(obj.user, "kyc", None)
        sa = getattr(obj.user, "salary_account", None)
        return bool(kyc and kyc.status == "approved" and sa and sa.status == "active")

    def get_operational_note(self, obj) -> str | None:
        if obj.status != SplitRule.Status.ACTIVE:
            return None
        kyc = getattr(obj.user, "kyc", None)
        if not kyc or kyc.status != "approved":
            return "Rule cannot execute until identity verification is approved."
        sa = getattr(obj.user, "salary_account", None)
        if not sa or sa.status != "active":
            return "Rule cannot execute until your salary account is active."
        return None


class CreateSplitRuleSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80)
    destination_type = serializers.ChoiceField(choices=SplitRule.DestinationType.choices)
    destination_id = serializers.UUIDField()
    method = serializers.ChoiceField(choices=SplitRule.Method.choices)
    fixed_amount_minor = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    percentage_bps = serializers.IntegerField(min_value=1, max_value=10_000, required=False, allow_null=True)
    priority = serializers.IntegerField(min_value=1, max_value=10)

    def validate(self, attrs):
        if attrs["method"] == SplitRule.Method.FIXED:
            if not attrs.get("fixed_amount_minor"):
                raise serializers.ValidationError({"fixed_amount_minor": "Required for fixed-amount rules."})
            attrs["percentage_bps"] = None
        else:
            if not attrs.get("percentage_bps"):
                raise serializers.ValidationError({"percentage_bps": "Required for percentage rules (1..10000 bps)."})
            attrs["fixed_amount_minor"] = None
        return attrs


class UpdateSplitRuleSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80, required=False)
    method = serializers.ChoiceField(choices=SplitRule.Method.choices, required=False)
    fixed_amount_minor = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    percentage_bps = serializers.IntegerField(min_value=1, max_value=10_000, required=False, allow_null=True)
    priority = serializers.IntegerField(min_value=1, max_value=10, required=False)

    def validate(self, attrs):
        rule = self.context.get("rule")
        method = attrs.get("method", rule.method if rule else None)
        if method == SplitRule.Method.FIXED:
            fixed = attrs.get("fixed_amount_minor", rule.fixed_amount_minor if rule else None)
            if not fixed:
                raise serializers.ValidationError({"fixed_amount_minor": "Required for fixed-amount rules."})
        elif method == SplitRule.Method.PERCENTAGE:
            bps = attrs.get("percentage_bps", rule.percentage_bps if rule else None)
            if not bps:
                raise serializers.ValidationError({"percentage_bps": "Required for percentage rules."})
        return attrs


class SplitAllocationSerializer(serializers.ModelSerializer):
    transaction_reference = serializers.SerializerMethodField()

    class Meta:
        model = SplitAllocation
        fields = [
            "id",
            "rule_id",
            "rule_name",
            "priority",
            "method",
            "allocation_value",
            "destination_type",
            "destination_label",
            "requested_minor",
            "allocated_minor",
            "available_before_minor",
            "status",
            "skip_reason",
            "failure_reason",
            "transaction_reference",
            "created_at",
        ]
        read_only_fields = fields

    def get_transaction_reference(self, obj) -> str | None:
        return obj.financial_transaction.reference if obj.financial_transaction else None


class SplitExecutionSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = SplitExecution
        fields = [
            "id",
            "reference",
            "trigger",
            "pay_cycle",
            "currency",
            "base_amount_minor",
            "total_wallets_minor",
            "total_beneficiaries_minor",
            "remaining_minor",
            "status",
            "created_at",
            "completed_at",
        ]
        read_only_fields = fields


class SplitExecutionDetailSerializer(SplitExecutionSummarySerializer):
    allocations = SplitAllocationSerializer(many=True, read_only=True)

    class Meta(SplitExecutionSummarySerializer.Meta):
        fields = SplitExecutionSummarySerializer.Meta.fields + ["allocations"]
