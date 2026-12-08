from django.db.models import Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import exceptions, status
from rest_framework.generics import ListAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.accounts.serializers import (
    ChangePasswordSerializer,
    EmailOnlySerializer,
    LoginSerializer,
    PasswordResetSerializer,
    UserSerializer,
)
from apps.accounts.services import change_password, login_user, request_password_reset, reset_password
from apps.adminpanel.models import AdminPayinRun
from apps.adminpanel.serializers import (
    AdminPayinRunSerializer,
    AdminProfileUpdateSerializer,
    AdminSalaryPaymentSerializer,
    AdminUserListSerializer,
    AuditLogSerializer,
    CreateAdminPayinSerializer,
    ReconciliationIssueSerializer,
    serialize_masked_beneficiary,
)
from apps.audit.models import AuditLog
from apps.audit.services import audit
from apps.beneficiaries.models import Beneficiary
from apps.core.exceptions import DomainError
from apps.core.idempotency import run_idempotent
from apps.core.permissions import IsPlatformAdmin
from apps.core.refs import generate_reference
from apps.kyc.models import KycStatus
from apps.kyc.serializers import KycStatusSerializer
from apps.payments.models import ReconciliationIssue, SalaryAccount, SalaryPayment
from apps.payments.ports import ProviderError
from apps.payments.router import payment_provider_for
from apps.payments.serializers import SalaryAccountSerializer
from apps.splits.models import SplitExecution, SplitRule
from apps.splits.serializers import (
    SplitExecutionDetailSerializer,
    SplitExecutionSummarySerializer,
    SplitRuleSerializer,
)
from apps.wallets.models import Wallet
from apps.wallets.serializers import WalletSerializer


def _require_payin_eligible(target_user: User) -> SalaryAccount:
    kyc = getattr(target_user, "kyc", None)
    if not kyc or kyc.status != KycStatus.APPROVED:
        raise DomainError(
            "User is not eligible for salary pay-in: identity verification is not approved.",
            code="user_not_payin_eligible",
            details={"reason": "kyc_not_approved"},
        )
    sa = getattr(target_user, "salary_account", None)
    if not sa or sa.status != SalaryAccount.Status.ACTIVE:
        raise DomainError(
            "User is not eligible for salary pay-in: dedicated salary account is not active.",
            code="user_not_payin_eligible",
            details={"reason": "salary_account_not_active"},
        )
    return sa


# --- Admin Auth & Profile (FR-29, FR-33) ------------------------------------


@extend_schema(tags=["Admin Auth"], request=LoginSerializer, responses={200: dict})
class AdminLoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = "auth"

    def post(self, request):
        s = LoginSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        res = login_user(
            email=s.validated_data["email"],
            password=s.validated_data["password"],
            expected_role=User.Role.ADMIN,
            request=request,
        )
        return Response(
            {
                "access": res["access"],
                "refresh": res["refresh"],
                "admin": UserSerializer(res["user"]).data,
            }
        )


@extend_schema(tags=["Admin Auth"], request=EmailOnlySerializer, responses={200: dict})
class AdminForgotPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = "otp"

    def post(self, request):
        s = EmailOnlySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        request_password_reset(email=s.validated_data["email"], role=User.Role.ADMIN, request=request)
        return Response({"message": "If an administrator account exists for that email, a reset link was sent."})


@extend_schema(tags=["Admin Auth"], request=PasswordResetSerializer, responses={200: dict})
class AdminResetPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = "auth"

    def post(self, request):
        s = PasswordResetSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        reset_password(
            token=s.validated_data["token"],
            new_password=s.validated_data["password"],
            expected_role=User.Role.ADMIN,
            request=request,
        )
        return Response({"message": "Administrator password reset successfully."})


@extend_schema(tags=["Admin Profile"])
class AdminMeView(APIView):
    permission_classes = [IsPlatformAdmin]

    @extend_schema(responses={200: UserSerializer})
    def get(self, request):
        return Response(UserSerializer(request.user).data)

    @extend_schema(request=AdminProfileUpdateSerializer, responses={200: UserSerializer})
    def patch(self, request):
        s = AdminProfileUpdateSerializer(instance=request.user, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        s.save()
        audit(
            "admin.profile_updated",
            actor=request.user,
            target=request.user,
            metadata={"fields": list(s.validated_data.keys())},
            request=request,
        )
        return Response(UserSerializer(request.user).data)


@extend_schema(tags=["Admin Profile"], request=ChangePasswordSerializer, responses={200: dict})
class AdminChangePasswordView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request):
        s = ChangePasswordSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        change_password(
            user=request.user,
            current_password=s.validated_data["current_password"],
            new_password=s.validated_data["new_password"],
            request=request,
        )
        return Response({"message": "Administrator password updated."})


# --- Admin Overview & Inspection (FR-30, FR-31) -----------------------------


@extend_schema(tags=["Admin"], responses={200: dict})
class AdminStatsView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        customers = User.objects.filter(role=User.Role.CUSTOMER)
        total_users = customers.count()
        verified_users = customers.filter(kyc__status=KycStatus.APPROVED).count()
        confirmed_payments = SalaryPayment.objects.filter(status=SalaryPayment.Status.CONFIRMED)
        total_salary = int(confirmed_payments.aggregate(s=Coalesce(Sum("amount_minor"), 0))["s"])
        live_salary = int(confirmed_payments.filter(is_test=False).aggregate(s=Coalesce(Sum("amount_minor"), 0))["s"])
        test_salary = int(confirmed_payments.filter(is_test=True).aggregate(s=Coalesce(Sum("amount_minor"), 0))["s"])

        return Response(
            {
                "total_registered_users": total_users,
                "verified_users": verified_users,
                "unverified_users": total_users - verified_users,
                "total_confirmed_salary_minor": total_salary,
                "salary_breakdown_minor": {"live": live_salary, "test": test_salary},
                "currency": "NGN",
            }
        )


@extend_schema(tags=["Admin"])
class AdminUserListView(ListAPIView):
    permission_classes = [IsPlatformAdmin]
    serializer_class = AdminUserListSerializer

    def get_queryset(self):
        qs = User.objects.filter(role=User.Role.CUSTOMER).select_related("kyc", "salary_account")
        p = self.request.query_params
        search = (p.get("search") or "").strip()
        if search:
            qs = qs.filter(
                Q(email__icontains=search) | Q(first_name__icontains=search) | Q(last_name__icontains=search)
            )
        if p.get("kyc_status"):
            if p["kyc_status"] == "not_started":
                qs = qs.filter(Q(kyc__isnull=True) | Q(kyc__status=KycStatus.NOT_STARTED))
            else:
                qs = qs.filter(kyc__status=p["kyc_status"])
        if p.get("payin_eligible") in ("true", "1"):
            qs = qs.filter(kyc__status=KycStatus.APPROVED, salary_account__status=SalaryAccount.Status.ACTIVE)
        elif p.get("payin_eligible") in ("false", "0"):
            qs = qs.exclude(kyc__status=KycStatus.APPROVED, salary_account__status=SalaryAccount.Status.ACTIVE)
        return qs


@extend_schema(tags=["Admin"], responses={200: dict})
class AdminUserDetailView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request, user_id):
        target = get_object_or_404(
            User.objects.select_related("kyc", "salary_account__ledger_account"),
            id=user_id,
            role=User.Role.CUSTOMER,
        )
        kyc = getattr(target, "kyc", None)
        sa = getattr(target, "salary_account", None)
        wallets = Wallet.objects.filter(user=target)
        beneficiaries = Beneficiary.objects.filter(user=target)
        rules = SplitRule.objects.select_related("wallet", "beneficiary", "user").filter(user=target, is_deleted=False)
        payments = SalaryPayment.objects.select_related("financial_transaction").filter(user=target)[:20]
        executions = SplitExecution.objects.filter(user=target)[:20]

        eligible = bool(kyc and kyc.status == KycStatus.APPROVED and sa and sa.status == SalaryAccount.Status.ACTIVE)
        return Response(
            {
                "user": UserSerializer(target).data,
                "kyc": KycStatusSerializer(kyc).data if kyc else {"status": "not_started"},
                "salary_account": SalaryAccountSerializer(sa).data if sa else None,
                "payin_eligible": eligible,
                "wallets": WalletSerializer(wallets, many=True).data,
                "beneficiaries": [serialize_masked_beneficiary(b) for b in beneficiaries],
                "split_rules": SplitRuleSerializer(rules, many=True).data,
                "salary_transactions": AdminSalaryPaymentSerializer(payments, many=True).data,
                "split_executions": SplitExecutionSummarySerializer(executions, many=True).data,
            }
        )


@extend_schema(tags=["Admin"])
class AdminSalaryTransactionListView(ListAPIView):
    permission_classes = [IsPlatformAdmin]
    serializer_class = AdminSalaryPaymentSerializer

    def get_queryset(self):
        qs = SalaryPayment.objects.select_related("user", "financial_transaction")
        p = self.request.query_params
        if p.get("user"):
            qs = qs.filter(user_id=p["user"])
        if p.get("status"):
            qs = qs.filter(status=p["status"])
        if p.get("from"):
            qs = qs.filter(received_at__date__gte=p["from"])
        if p.get("to"):
            qs = qs.filter(received_at__date__lte=p["to"])
        search = (p.get("search") or "").strip()
        if search:
            qs = qs.filter(Q(provider_reference__icontains=search) | Q(user__email__icontains=search))
        return qs


@extend_schema(tags=["Admin"], responses={200: AdminSalaryPaymentSerializer})
class AdminSalaryTransactionDetailView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request, payment_id):
        sp = get_object_or_404(SalaryPayment.objects.select_related("user", "financial_transaction", "split_execution"), id=payment_id)
        data = AdminSalaryPaymentSerializer(sp).data
        if sp.split_execution:
            data["split_execution"] = SplitExecutionDetailSerializer(
                SplitExecution.objects.prefetch_related("allocations__financial_transaction").get(id=sp.split_execution_id)
            ).data
        return Response(data)


@extend_schema(tags=["Admin"], responses={200: SplitExecutionDetailSerializer})
class AdminExecutionDetailView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request, execution_id):
        execution = get_object_or_404(
            SplitExecution.objects.prefetch_related("allocations__financial_transaction"),
            id=execution_id,
        )
        return Response(SplitExecutionDetailSerializer(execution).data)


# --- Admin-Initiated Salary Pay-in Testing (FR-32) --------------------------


@extend_schema(tags=["Admin Pay-in"], responses={200: dict})
class AdminPayinPreviewView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        uid = request.query_params.get("user_id")
        if not uid:
            raise exceptions.ValidationError({"user_id": "Query parameter user_id is required."})
        target = get_object_or_404(
            User.objects.select_related("kyc", "salary_account__ledger_account"),
            id=uid,
            role=User.Role.CUSTOMER,
        )
        sa = _require_payin_eligible(target)
        active_rules = SplitRule.objects.select_related("wallet", "beneficiary", "user").filter(
            user=target, status=SplitRule.Status.ACTIVE, is_deleted=False
        )
        return Response(
            {
                "user": {"id": str(target.id), "email": target.email, "full_name": target.full_name},
                "salary_account": SalaryAccountSerializer(sa).data,
                "active_split_rules": SplitRuleSerializer(active_rules, many=True).data,
            }
        )


@extend_schema(tags=["Admin Pay-in"])
class AdminPayinRunListCreateView(APIView):
    permission_classes = [IsPlatformAdmin]
    throttle_scope = "money"

    @extend_schema(responses={200: AdminPayinRunSerializer(many=True)})
    def get(self, request):
        runs = AdminPayinRun.objects.select_related(
            "admin", "user", "salary_payment__split_execution"
        ).prefetch_related("salary_payment__split_execution__allocations")[:50]
        return Response(AdminPayinRunSerializer(runs, many=True).data)

    @extend_schema(request=CreateAdminPayinSerializer, responses={201: AdminPayinRunSerializer})
    def post(self, request):
        s = CreateAdminPayinSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        uid = s.validated_data["user_id"]
        amount = s.validated_data["amount_minor"]

        target = get_object_or_404(
            User.objects.select_related("kyc", "salary_account__ledger_account"),
            id=uid,
            role=User.Role.CUSTOMER,
        )
        sa = _require_payin_eligible(target)

        def initiate(idem_key):
            provider = payment_provider_for(target)
            ref = generate_reference("ADMPAY")
            run = AdminPayinRun.objects.create(
                admin=request.user,
                user=target,
                amount_minor=amount,
                currency="NGN",
                idempotency_key=idem_key,
                status=AdminPayinRun.Status.AWAITING_PAYMENT,
                provider=provider.name,
                provider_reference=ref,
            )
            try:
                res = provider.pay_in(
                    user=target,
                    amount_minor=amount,
                    reference=ref,
                    metadata={
                        "kind": "salary_payin",
                        "user_id": str(target.id),
                        "admin_run_id": str(run.id),
                        "admin_id": str(request.user.id),
                    },
                )
            except ProviderError as exc:
                run.status = AdminPayinRun.Status.FAILED
                run.save(update_fields=["status", "updated_at"])
                raise DomainError(f"Provider rejected pay-in initialization: {exc.message}", code="provider_error") from exc

            run.provider_reference = res.get("provider_reference") or ref
            run.checkout_url = res.get("checkout_url") or ""
            run.save(update_fields=["provider_reference", "checkout_url", "updated_at"])
            audit(
                "admin.payin_initiated",
                actor=request.user,
                target=run,
                metadata={"user_id": str(target.id), "amount_minor": amount, "provider_reference": run.provider_reference},
                request=request,
            )
            data = AdminPayinRunSerializer(run).data
            data["dva_details"] = {
                "bank_name": sa.bank_name,
                "account_number": sa.account_number,
                "account_name": sa.account_name,
            }
            data["note"] = (
                "Pay-in is awaiting provider confirmation. Complete payment via checkout_url (test card) "
                "or send a test transfer to the user's DVA; PaySplit will execute the split upon webhook confirmation."
            )
            return status.HTTP_201_CREATED, data

        return run_idempotent(
            request=request,
            scope="admin_payin",
            payload={"user_id": str(uid), "amount_minor": amount},
            action=initiate,
        )


@extend_schema(tags=["Admin Pay-in"], responses={200: AdminPayinRunSerializer})
class AdminPayinRunDetailView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request, run_id):
        run = get_object_or_404(
            AdminPayinRun.objects.select_related("admin", "user", "salary_payment__split_execution").prefetch_related(
                "salary_payment__split_execution__allocations__financial_transaction"
            ),
            id=run_id,
        )
        return Response(AdminPayinRunSerializer(run).data)


# --- Admin Ops: Reconciliation & Audit Logs ---------------------------------


@extend_schema(tags=["Admin Ops"])
class AdminReconciliationIssueListView(ListAPIView):
    permission_classes = [IsPlatformAdmin]
    serializer_class = ReconciliationIssueSerializer

    def get_queryset(self):
        qs = ReconciliationIssue.objects.all()
        if self.request.query_params.get("unresolved") in ("true", "1"):
            qs = qs.filter(resolved_at__isnull=True)
        return qs


@extend_schema(tags=["Admin Ops"], request=dict, responses={200: ReconciliationIssueSerializer})
class AdminReconciliationIssueResolveView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request, issue_id):
        issue = get_object_or_404(ReconciliationIssue, id=issue_id)
        issue.resolved_at = timezone.now()
        issue.resolved_by = request.user
        issue.resolution_note = str(request.data.get("note") or "")[:255]
        issue.save(update_fields=["resolved_at", "resolved_by", "resolution_note"])
        audit("admin.reconciliation_resolved", actor=request.user, target=issue, metadata={"note": issue.resolution_note}, request=request)
        return Response(ReconciliationIssueSerializer(issue).data)


@extend_schema(tags=["Admin Ops"])
class AdminAuditLogListView(ListAPIView):
    permission_classes = [IsPlatformAdmin]
    serializer_class = AuditLogSerializer

    def get_queryset(self):
        qs = AuditLog.objects.select_related("actor")
        p = self.request.query_params
        if p.get("actor"):
            qs = qs.filter(actor_id=p["actor"])
        if p.get("action"):
            qs = qs.filter(action__icontains=p["action"])
        if p.get("from"):
            qs = qs.filter(created_at__date__gte=p["from"])
        if p.get("to"):
            qs = qs.filter(created_at__date__lte=p["to"])
        return qs
