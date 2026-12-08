from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.beneficiaries.models import Beneficiary
from apps.beneficiaries.serializers import (
    BankSerializer,
    BeneficiarySerializer,
    CreateBeneficiarySerializer,
    ResolveBankAccountSerializer,
    UpdateBeneficiarySerializer,
)
from apps.beneficiaries.services import (
    archive_beneficiary,
    create_beneficiary,
    list_supported_banks,
    resolve_bank_account,
    update_beneficiary,
)
from apps.core.permissions import IsCustomer
from apps.transactions.models import FinancialTransaction
from apps.transactions.serializers import FinancialTransactionSerializer


@extend_schema(tags=["Banks"], responses={200: BankSerializer(many=True)})
class BankListView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        return Response(list_supported_banks(request.user))


@extend_schema(tags=["Banks"], request=ResolveBankAccountSerializer, responses={200: dict})
class BankResolveView(APIView):
    permission_classes = [IsCustomer]
    throttle_scope = "otp"

    def post(self, request):
        s = ResolveBankAccountSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        res = resolve_bank_account(
            user=request.user,
            account_number=s.validated_data["account_number"],
            bank_code=s.validated_data["bank_code"],
        )
        return Response(res)


@extend_schema(tags=["Beneficiaries"])
class BeneficiaryListCreateView(APIView):
    permission_classes = [IsCustomer]

    @extend_schema(responses={200: BeneficiarySerializer(many=True)})
    def get(self, request):
        qs = Beneficiary.objects.filter(user=request.user, is_archived=False)
        return Response(BeneficiarySerializer(qs, many=True).data)

    @extend_schema(request=CreateBeneficiarySerializer, responses={201: BeneficiarySerializer})
    def post(self, request):
        s = CreateBeneficiarySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        b = create_beneficiary(
            user=request.user,
            name=d["name"],
            category=d["category"],
            bank_code=d["bank_code"],
            bank_name=d.get("bank_name", ""),
            account_number=d["account_number"],
            narration=d.get("narration", ""),
            request=request,
        )
        return Response(BeneficiarySerializer(b).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["Beneficiaries"])
class BeneficiaryDetailView(APIView):
    permission_classes = [IsCustomer]

    def _get(self, request, beneficiary_id):
        return get_object_or_404(Beneficiary, id=beneficiary_id, user=request.user, is_archived=False)

    @extend_schema(responses={200: BeneficiarySerializer})
    def get(self, request, beneficiary_id):
        b = self._get(request, beneficiary_id)
        data = BeneficiarySerializer(b).data
        recent = FinancialTransaction.objects.filter(user=request.user, beneficiary=b)[:10]
        data["recent_transfers"] = FinancialTransactionSerializer(recent, many=True).data
        return Response(data)

    @extend_schema(request=UpdateBeneficiarySerializer, responses={200: BeneficiarySerializer})
    def patch(self, request, beneficiary_id):
        b = self._get(request, beneficiary_id)
        s = UpdateBeneficiarySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        updated = update_beneficiary(beneficiary=b, data=s.validated_data, request=request)
        return Response(BeneficiarySerializer(updated).data)

    @extend_schema(responses={204: None})
    def delete(self, request, beneficiary_id):
        b = self._get(request, beneficiary_id)
        archive_beneficiary(beneficiary=b, request=request)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Beneficiaries"])
class BeneficiaryTransfersView(ListAPIView):
    permission_classes = [IsCustomer]
    serializer_class = FinancialTransactionSerializer

    def get_queryset(self):
        b = get_object_or_404(Beneficiary, id=self.kwargs["beneficiary_id"], user=self.request.user)
        return FinancialTransaction.objects.filter(user=self.request.user, beneficiary=b)
