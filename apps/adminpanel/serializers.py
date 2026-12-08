from rest_framework import serializers

from apps.accounts.models import User
from apps.adminpanel.models import AdminPayinRun
from apps.audit.models import AuditLog
from apps.core.crypto import mask
from apps.payments.models import ReconciliationIssue, SalaryAccount, SalaryPayment
from apps.splits.serializers import SplitExecutionDetailSerializer


class AdminProfileUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["first_name", "last_name", "phone"]


class AdminUserListSerializer(serializers.ModelSerializer):
    kyc_status = serializers.SerializerMethodField()
    salary_account_status = serializers.SerializerMethodField()
    payin_eligible = serializers.SerializerMethodField()
    ineligible_reason = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "first_name",
            "last_name",
            "country",
            "email_verified_at",
            "kyc_status",
            "salary_account_status",
            "payin_eligible",
            "ineligible_reason",
            "is_active",
            "created_at",
        ]
        read_only_fields = fields

    def _kyc_status(self, obj) -> str:
        kyc = getattr(obj, "kyc", None)
        return kyc.status if kyc else "not_started"

    def _sa_status(self, obj) -> str:
        sa = getattr(obj, "salary_account", None)
        return sa.status if sa else "not_provisioned"

    def get_kyc_status(self, obj) -> str:
        return self._kyc_status(obj)

    def get_salary_account_status(self, obj) -> str:
        return self._sa_status(obj)

    def get_payin_eligible(self, obj) -> bool:
        return self._kyc_status(obj) == "approved" and self._sa_status(obj) == SalaryAccount.Status.ACTIVE

    def get_ineligible_reason(self, obj) -> str | None:
        if self._kyc_status(obj) != "approved":
            return "kyc_not_approved"
        if self._sa_status(obj) != SalaryAccount.Status.ACTIVE:
            return "salary_account_not_active"
        return None


class AdminSalaryPaymentSerializer(serializers.ModelSerializer):
    user_email = serializers.EmailField(source="user.email", read_only=True)
    user_name = serializers.CharField(source="user.full_name", read_only=True)
    transaction_reference = serializers.SerializerMethodField()

    class Meta:
        model = SalaryPayment
        fields = [
            "id",
            "user_id",
            "user_email",
            "user_name",
            "provider",
            "provider_reference",
            "transaction_reference",
            "amount_minor",
            "fee_minor",
            "currency",
            "status",
            "pay_cycle",
            "source",
            "is_test",
            "split_status",
            "split_execution_id",
            "received_at",
            "created_at",
        ]
        read_only_fields = fields

    def get_transaction_reference(self, obj) -> str | None:
        return obj.financial_transaction.reference if obj.financial_transaction else None


class CreateAdminPayinSerializer(serializers.Serializer):
    user_id = serializers.UUIDField()
    amount_minor = serializers.IntegerField(min_value=100)


class AdminPayinRunSerializer(serializers.ModelSerializer):
    admin_email = serializers.EmailField(source="admin.email", read_only=True)
    user_email = serializers.EmailField(source="user.email", read_only=True)
    confirmed_amount_minor = serializers.SerializerMethodField()
    split_execution = serializers.SerializerMethodField()

    class Meta:
        model = AdminPayinRun
        fields = [
            "id",
            "admin_id",
            "admin_email",
            "user_id",
            "user_email",
            "amount_minor",
            "confirmed_amount_minor",
            "currency",
            "status",
            "provider",
            "provider_reference",
            "checkout_url",
            "split_execution",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_confirmed_amount_minor(self, obj) -> int | None:
        return obj.salary_payment.amount_minor if obj.salary_payment else None

    def get_split_execution(self, obj) -> dict | None:
        if obj.salary_payment and obj.salary_payment.split_execution:
            return SplitExecutionDetailSerializer(obj.salary_payment.split_execution).data
        return None


class ReconciliationIssueSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReconciliationIssue
        fields = ["id", "kind", "reference", "details", "detected_at", "resolved_at", "resolved_by_id", "resolution_note"]
        read_only_fields = fields


class AuditLogSerializer(serializers.ModelSerializer):
    actor_email = serializers.SerializerMethodField()

    class Meta:
        model = AuditLog
        fields = ["id", "actor_id", "actor_email", "actor_role", "action", "target_type", "target_id", "metadata", "ip", "created_at"]
        read_only_fields = fields

    def get_actor_email(self, obj) -> str | None:
        return obj.actor.email if obj.actor else None


def serialize_masked_beneficiary(b) -> dict:
    return {
        "id": str(b.id),
        "name": b.name,
        "category": b.category,
        "bank_name": b.bank_name,
        "account_name": b.account_name,
        "account_number_masked": mask(b.account_number_last4),
        "is_archived": b.is_archived,
    }
