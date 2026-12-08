from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.services import current_pay_cycle, next_expected_salary_date
from apps.core.idempotency import run_idempotent
from apps.core.permissions import IsCustomer
from apps.payments.models import SalaryPayment
from apps.splits.models import SplitAllocation, SplitExecution, SplitRule
from apps.splits.serializers import (
    CreateSplitRuleSerializer,
    SplitAllocationSerializer,
    SplitExecutionDetailSerializer,
    SplitExecutionSummarySerializer,
    SplitRuleSerializer,
    UpdateSplitRuleSerializer,
)
from apps.splits.services import (
    activate_or_resume_rule,
    create_split_rule,
    delete_rule,
    execute_split,
    pause_rule,
    preview_split,
    update_split_rule,
)


@extend_schema(tags=["Split Rules"])
class SplitRuleListCreateView(APIView):
    permission_classes = [IsCustomer]

    @extend_schema(responses={200: SplitRuleSerializer(many=True)})
    def get(self, request):
        qs = SplitRule.objects.select_related("wallet", "beneficiary", "user").filter(
            user=request.user, is_deleted=False
        )
        status_filter = request.query_params.get("status")
        if status_filter in (SplitRule.Status.ACTIVE, SplitRule.Status.PAUSED, SplitRule.Status.DRAFT):
            qs = qs.filter(status=status_filter)
        return Response(SplitRuleSerializer(qs, many=True).data)

    @extend_schema(request=CreateSplitRuleSerializer, responses={201: SplitRuleSerializer})
    def post(self, request):
        s = CreateSplitRuleSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        rule = create_split_rule(
            user=request.user,
            name=d["name"],
            destination_type=d["destination_type"],
            destination_id=d["destination_id"],
            method=d["method"],
            fixed_amount_minor=d.get("fixed_amount_minor"),
            percentage_bps=d.get("percentage_bps"),
            priority=d["priority"],
            request=request,
        )
        return Response(SplitRuleSerializer(rule).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["Split Rules"])
class SplitRuleDetailView(APIView):
    permission_classes = [IsCustomer]

    def _get(self, request, rule_id):
        return get_object_or_404(
            SplitRule.objects.select_related("wallet", "beneficiary", "user"),
            id=rule_id,
            user=request.user,
            is_deleted=False,
        )

    @extend_schema(responses={200: SplitRuleSerializer})
    def get(self, request, rule_id):
        return Response(SplitRuleSerializer(self._get(request, rule_id)).data)

    @extend_schema(request=UpdateSplitRuleSerializer, responses={200: SplitRuleSerializer})
    def patch(self, request, rule_id):
        rule = self._get(request, rule_id)
        s = UpdateSplitRuleSerializer(data=request.data, context={"rule": rule})
        s.is_valid(raise_exception=True)
        updated = update_split_rule(rule=rule, data=s.validated_data, request=request)
        return Response(SplitRuleSerializer(updated).data)

    @extend_schema(responses={204: None})
    def delete(self, request, rule_id):
        rule = self._get(request, rule_id)
        delete_rule(rule=rule, request=request)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Split Rules"], request=None, responses={200: SplitRuleSerializer})
class SplitRuleActivateView(APIView):
    permission_classes = [IsCustomer]

    def post(self, request, rule_id):
        rule = get_object_or_404(SplitRule, id=rule_id, user=request.user, is_deleted=False)
        return Response(SplitRuleSerializer(activate_or_resume_rule(rule=rule, request=request)).data)


@extend_schema(tags=["Split Rules"], request=None, responses={200: SplitRuleSerializer})
class SplitRulePauseView(APIView):
    permission_classes = [IsCustomer]

    def post(self, request, rule_id):
        rule = get_object_or_404(SplitRule, id=rule_id, user=request.user, is_deleted=False)
        return Response(SplitRuleSerializer(pause_rule(rule=rule, request=request)).data)


@extend_schema(tags=["Split Rules"])
class SplitRuleExecutionsView(ListAPIView):
    permission_classes = [IsCustomer]
    serializer_class = SplitAllocationSerializer

    def get_queryset(self):
        rule = get_object_or_404(SplitRule, id=self.kwargs["rule_id"], user=self.request.user)
        return SplitAllocation.objects.select_related("financial_transaction").filter(rule=rule).order_by("-created_at")


@extend_schema(tags=["Splits"], responses={200: dict})
class SplitNextView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        cycle = current_pay_cycle(request.user)
        received = SalaryPayment.objects.filter(
            user=request.user, pay_cycle=cycle, status=SalaryPayment.Status.CONFIRMED
        ).exists()
        nxt = next_expected_salary_date(request.user.expected_salary_day, today=timezone.localdate())
        unprocessed = SalaryPayment.objects.filter(
            user=request.user,
            status=SalaryPayment.Status.CONFIRMED,
            split_status=SalaryPayment.SplitStatus.UNPROCESSED,
        ).exists()
        return Response(
            {
                "expected_salary_day": request.user.expected_salary_day,
                "next_expected_salary_date": nxt.isoformat() if nxt else None,
                "next_expected_split_date": nxt.isoformat() if nxt else None,
                "label": "expected",
                "salary_status": "received" if received else "awaited",
                "run_now_available": unprocessed,
            }
        )


@extend_schema(tags=["Splits"], responses={200: dict})
class SplitPreviewView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        return Response(preview_split(request.user))


@extend_schema(tags=["Splits"], request=None, responses={201: SplitExecutionDetailSerializer})
class SplitRunNowView(APIView):
    permission_classes = [IsCustomer]
    throttle_scope = "money"

    def post(self, request):
        def do_run(idem_key):
            execution = execute_split(
                user=request.user,
                trigger=SplitExecution.Trigger.MANUAL,
                idempotency_key=idem_key,
                initiated_by=request.user,
                request=request,
            )
            execution = SplitExecution.objects.prefetch_related("allocations__financial_transaction").get(
                id=execution.id
            )
            return status.HTTP_201_CREATED, SplitExecutionDetailSerializer(execution).data

        return run_idempotent(
            request=request,
            scope="split_run_now",
            payload={"action": "run_now"},
            action=do_run,
        )


@extend_schema(tags=["Splits"])
class SplitExecutionListView(ListAPIView):
    permission_classes = [IsCustomer]
    serializer_class = SplitExecutionSummarySerializer

    def get_queryset(self):
        qs = SplitExecution.objects.filter(user=self.request.user)
        st = self.request.query_params.get("status")
        if st:
            qs = qs.filter(status=st)
        date_from = self.request.query_params.get("from")
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        date_to = self.request.query_params.get("to")
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        return qs


@extend_schema(tags=["Splits"], responses={200: SplitExecutionDetailSerializer})
class SplitExecutionDetailView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request, execution_id):
        execution = get_object_or_404(
            SplitExecution.objects.prefetch_related("allocations__financial_transaction"),
            id=execution_id,
            user=request.user,
        )
        return Response(SplitExecutionDetailSerializer(execution).data)
