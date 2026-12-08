from rest_framework import serializers

from apps.ledger.services import get_balance
from apps.payments.models import SalaryAccount


class SalaryAccountSerializer(serializers.ModelSerializer):
    balance_minor = serializers.SerializerMethodField()
    next_step = serializers.SerializerMethodField()

    class Meta:
        model = SalaryAccount
        fields = [
            "id",
            "status",
            "provider",
            "account_number",
            "account_name",
            "bank_name",
            "currency",
            "balance_minor",
            "failure_reason",
            "next_step",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_balance_minor(self, obj) -> int:
        return get_balance(obj.ledger_account)

    def get_next_step(self, obj) -> str | None:
        if obj.status == SalaryAccount.Status.ACTIVE:
            return None
        if obj.status == SalaryAccount.Status.PENDING:
            return "Provisioning is in progress. Please check back shortly."
        return "Retry provisioning via POST /api/v1/salary-account/provision."
