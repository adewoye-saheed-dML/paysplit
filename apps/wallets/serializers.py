from django.db.models import Sum
from django.db.models.functions import Coalesce
from rest_framework import serializers

from apps.ledger.services import get_wallet_totals
from apps.wallets.models import Wallet, WalletCategory


class LinkedRuleSummarySerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    method = serializers.CharField()
    fixed_amount_minor = serializers.IntegerField(allow_null=True)
    percentage_bps = serializers.IntegerField(allow_null=True)
    priority = serializers.IntegerField()
    status = serializers.CharField()


class WalletSerializer(serializers.ModelSerializer):
    balance_minor = serializers.SerializerMethodField()
    total_allocated_minor = serializers.SerializerMethodField()
    total_moved_to_salary_minor = serializers.SerializerMethodField()
    pending_minor = serializers.SerializerMethodField()
    target_progress_bps = serializers.SerializerMethodField()
    split_rule = serializers.SerializerMethodField()

    class Meta:
        model = Wallet
        fields = [
            "id",
            "name",
            "category",
            "target_amount_minor",
            "target_progress_bps",
            "description",
            "currency",
            "balance_minor",
            "total_allocated_minor",
            "total_moved_to_salary_minor",
            "pending_minor",
            "split_rule",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "currency",
            "balance_minor",
            "total_allocated_minor",
            "total_moved_to_salary_minor",
            "pending_minor",
            "target_progress_bps",
            "split_rule",
            "created_at",
            "updated_at",
        ]

    def _totals(self, obj) -> dict:
        cache = getattr(obj, "_cached_totals", None)
        if cache is None:
            cache = get_wallet_totals(obj)
            obj._cached_totals = cache
        return cache

    def get_balance_minor(self, obj) -> int:
        return self._totals(obj)["balance_minor"]

    def get_total_allocated_minor(self, obj) -> int:
        return self._totals(obj)["total_allocated_minor"]

    def get_total_moved_to_salary_minor(self, obj) -> int:
        return self._totals(obj)["total_moved_to_salary_minor"]

    def get_pending_minor(self, obj) -> int:
        from apps.transactions.models import FinancialTransaction

        val = FinancialTransaction.objects.filter(wallet=obj, status__in=["pending", "retrying"]).aggregate(
            s=Coalesce(Sum("amount_minor"), 0)
        )["s"]
        return int(val)

    def get_target_progress_bps(self, obj) -> int | None:
        if not obj.target_amount_minor:
            return None
        bal = self._totals(obj)["balance_minor"]
        return min((bal * 10_000) // obj.target_amount_minor, 10_000)

    def get_split_rule(self, obj) -> dict | None:
        from apps.splits.models import SplitRule

        rule = SplitRule.objects.filter(wallet=obj, is_deleted=False).first()
        return LinkedRuleSummarySerializer(rule).data if rule else None


class CreateWalletSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80)
    category = serializers.ChoiceField(choices=WalletCategory.choices)
    target_amount_minor = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    description = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class UpdateWalletSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80, required=False)
    category = serializers.ChoiceField(choices=WalletCategory.choices, required=False)
    target_amount_minor = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    description = serializers.CharField(max_length=255, required=False, allow_blank=True)


class MoveToSalarySerializer(serializers.Serializer):
    amount_minor = serializers.IntegerField(min_value=1)
