import json

from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.permissions import IsCustomer
from apps.kyc.dojah import DojahProvider
from apps.kyc.router import get_kyc_config_for_country
from apps.kyc.serializers import KycStatusSerializer, SubmitIdentitySerializer, SubmitLivenessSerializer
from apps.kyc.services import apply_kyc_webhook_event, get_or_create_kyc, submit_identity, submit_liveness


@extend_schema(tags=["KYC"], responses={200: KycStatusSerializer})
class KycDetailView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        kyc = get_or_create_kyc(request.user)
        return Response(KycStatusSerializer(kyc).data)


@extend_schema(tags=["KYC"], responses={200: dict})
class KycConfigView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        return Response(get_kyc_config_for_country(request.user.country))


@extend_schema(tags=["KYC"], request=SubmitIdentitySerializer, responses={200: KycStatusSerializer})
class KycIdentityView(APIView):
    permission_classes = [IsCustomer]
    throttle_scope = "otp"

    def post(self, request):
        s = SubmitIdentitySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        kyc = submit_identity(
            user=request.user,
            id_type=s.validated_data["id_type"],
            id_number=s.validated_data["id_number"],
            request=request,
        )
        return Response(KycStatusSerializer(kyc).data)


@extend_schema(tags=["KYC"], request=SubmitLivenessSerializer, responses={200: KycStatusSerializer})
class KycLivenessView(APIView):
    permission_classes = [IsCustomer]
    throttle_scope = "otp"

    def post(self, request):
        s = SubmitLivenessSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        kyc = submit_liveness(
            user=request.user,
            selfie_b64=s.validated_data["selfie_image"],
            request=request,
        )
        return Response(KycStatusSerializer(kyc).data)


@csrf_exempt
@require_POST
def dojah_webhook(request):
    provider = DojahProvider()
    if not provider.verify_webhook(body=request.body, headers=request.headers):
        return HttpResponse(status=401)
    try:
        payload = json.loads(request.body)
    except ValueError:
        return HttpResponse(status=400)
    event = provider.handle_webhook(payload)
    apply_kyc_webhook_event(event)
    return HttpResponse(status=200)
