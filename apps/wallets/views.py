from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.services import audit
from apps.core.idempotency import run_idempotent
from apps.core.permissions import IsCustomer
from apps.transactions.models import FinancialTransaction
from apps.transactions.serializers import FinancialTransactionSerializer
from apps.wallets.models import Wallet
from apps.wallets.serializers import (
    CreateWalletSerializer,
    MoveToSalarySerializer,
    UpdateWalletSerializer,
    WalletSerializer,
)
from apps.wallets.services import archive_wallet, create_wallet, move_wallet_to_salary, preview_move_to_salary


@extend_schema(tags=["Wallets"])
class WalletListCreateView(APIView):
    permission_classes = [IsCustomer]

    @extend_schema(responses={200: WalletSerializer(many=True)})
    def get(self, request):
        wallets = Wallet.objects.filter(user=request.user, is_archived=False)
        return Response(WalletSerializer(wallets, many=True).data)

    @extend_schema(request=CreateWalletSerializer, responses={201: WalletSerializer})
    def post(self, request):
        s = CreateWalletSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        wallet = create_wallet(
            user=request.user,
            name=d["name"],
            category=d["category"],
            target_amount_minor=d.get("target_amount_minor"),
            description=d.get("description", ""),
            request=request,
        )
        return Response(WalletSerializer(wallet).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["Wallets"])
class WalletDetailView(APIView):
    permission_classes = [IsCustomer]

    def _get(self, request, wallet_id):
        return get_object_or_404(Wallet, id=wallet_id, user=request.user, is_archived=False)

    @extend_schema(responses={200: WalletSerializer})
    def get(self, request, wallet_id):
        wallet = self._get(request, wallet_id)
        data = WalletSerializer(wallet).data
        recent = FinancialTransaction.objects.filter(user=request.user, wallet=wallet)[:10]
        data["recent_transactions"] = FinancialTransactionSerializer(recent, many=True).data
        return Response(data)

    @extend_schema(request=UpdateWalletSerializer, responses={200: WalletSerializer})
    def patch(self, request, wallet_id):
        wallet = self._get(request, wallet_id)
        s = UpdateWalletSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        before = {k: getattr(wallet, k) for k in s.validated_data}
        for k, v in s.validated_data.items():
            setattr(wallet, k, v.strip() if isinstance(v, str) else v)
        wallet.save()
        audit(
            "wallet.updated",
            actor=request.user,
            target=wallet,
            metadata={"before": before, "after": s.validated_data},
            request=request,
        )
        return Response(WalletSerializer(wallet).data)

    @extend_schema(responses={204: None})
    def delete(self, request, wallet_id):
        wallet = self._get(request, wallet_id)
        archive_wallet(wallet=wallet, request=request)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Wallets"])
class WalletTransactionsView(ListAPIView):
    permission_classes = [IsCustomer]
    serializer_class = FinancialTransactionSerializer

    def get_queryset(self):
        wallet = get_object_or_404(Wallet, id=self.kwargs["wallet_id"], user=self.request.user)
        return FinancialTransaction.objects.filter(user=self.request.user, wallet=wallet)


@extend_schema(tags=["Wallets"], request=MoveToSalarySerializer, responses={200: dict})
class WalletMoveToSalaryPreviewView(APIView):
    permission_classes = [IsCustomer]

    def post(self, request, wallet_id):
        wallet = get_object_or_404(Wallet, id=wallet_id, user=request.user, is_archived=False)
        s = MoveToSalarySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        return Response(preview_move_to_salary(wallet=wallet, amount_minor=s.validated_data["amount_minor"]))


@extend_schema(tags=["Wallets"], request=MoveToSalarySerializer, responses={200: dict})
class WalletMoveToSalaryView(APIView):
    permission_classes = [IsCustomer]
    throttle_scope = "money"

    def post(self, request, wallet_id):
        wallet = get_object_or_404(Wallet, id=wallet_id, user=request.user, is_archived=False)
        s = MoveToSalarySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        amount = s.validated_data["amount_minor"]

        def do_move(idem_key):
            res = move_wallet_to_salary(wallet=wallet, amount_minor=amount, idempotency_key=idem_key, request=request)
            return status.HTTP_200_OK, res

        return run_idempotent(
            request=request,
            scope=f"wallet_move_to_salary:{wallet.id}",
            payload={"wallet_id": str(wallet.id), "amount_minor": amount},
            action=do_move,
        )
