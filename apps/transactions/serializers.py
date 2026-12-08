from rest_framework import serializers

from apps.transactions.models import FinancialTransaction


class FinancialTransactionSerializer(serializers.ModelSerializer):
    receipt_available = serializers.SerializerMethodField()
    status_note = serializers.SerializerMethodField()
    split_execution_reference = serializers.SerializerMethodField()

    class Meta:
        model = FinancialTransaction
        fields = [
            "id",
            "reference",
            "type",
            "status",
            "status_note",
            "amount_minor",
            "fee_minor",
            "currency",
            "description",
            "source_label",
            "destination_label",
            "wallet_id",
            "beneficiary_id",
            "split_execution_id",
            "split_execution_reference",
            "split_rule_name",
            "provider_reference",
            "failure_reason",
            "receipt_available",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_receipt_available(self, obj) -> bool:
        return obj.status == FinancialTransaction.Status.SUCCESS

    def get_status_note(self, obj) -> str | None:
        if obj.status == FinancialTransaction.Status.PENDING:
            return "Awaiting provider confirmation."
        if obj.status == FinancialTransaction.Status.RETRYING:
            return "Temporarily delayed; automatically retrying safely."
        return None

    def get_split_execution_reference(self, obj) -> str | None:
        return obj.split_execution.reference if obj.split_execution else None
