from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenRefreshView

from apps.accounts.models import User
from apps.accounts.serializers import (
    ChangePasswordSerializer,
    CloseAccountSerializer,
    EmailOnlySerializer,
    ExpectedSalaryDateSerializer,
    LoginSerializer,
    LogoutSerializer,
    PasswordResetSerializer,
    ProfileSetupSerializer,
    RegisterSerializer,
    UpdateMeSerializer,
    UserSerializer,
    VerifyEmailSerializer,
)
from apps.accounts.services import (
    change_password,
    close_customer_account,
    export_user_data,
    login_user,
    next_expected_salary_date,
    onboarding_status,
    register_customer,
    request_password_reset,
    resend_verification_email,
    reset_password,
    verify_email_token,
)
from apps.audit.services import audit
from apps.core.eligibility import limits_for_user
from apps.core.permissions import IsCustomer


@extend_schema(tags=["Auth"], request=RegisterSerializer, responses={201: dict})
class RegisterView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = "auth"

    def post(self, request):
        s = RegisterSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        register_customer(
            first_name=d["first_name"],
            last_name=d["last_name"],
            email=d["email"],
            password=d["password"],
            request=request,
        )
        return Response(
            {"message": "Account created. Check your email to verify your address."},
            status=status.HTTP_201_CREATED,
        )


@extend_schema(tags=["Auth"], request=VerifyEmailSerializer, responses={200: UserSerializer})
class VerifyEmailView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = "auth"

    def post(self, request):
        s = VerifyEmailSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = verify_email_token(token=s.validated_data["token"], request=request)
        return Response({"message": "Email verified successfully.", "user": UserSerializer(user).data})


@extend_schema(tags=["Auth"], request=EmailOnlySerializer, responses={200: dict})
class ResendVerificationView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = "otp"

    def post(self, request):
        s = EmailOnlySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        resend_verification_email(email=s.validated_data["email"], request=request)
        return Response({"message": "If an unverified account exists for that email, a verification link was sent."})


@extend_schema(tags=["Auth"], request=LoginSerializer, responses={200: dict})
class LoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = "auth"

    def post(self, request):
        s = LoginSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        res = login_user(
            email=s.validated_data["email"],
            password=s.validated_data["password"],
            expected_role=User.Role.CUSTOMER,
            request=request,
        )
        return Response(
            {
                "access": res["access"],
                "refresh": res["refresh"],
                "user": UserSerializer(res["user"]).data,
            }
        )


@extend_schema(tags=["Auth"])
class RefreshView(TokenRefreshView):
    permission_classes = [AllowAny]
    throttle_scope = "auth"


@extend_schema(tags=["Auth"], request=LogoutSerializer, responses={200: dict})
class LogoutView(APIView):
    def post(self, request):
        s = LogoutSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        try:
            RefreshToken(s.validated_data["refresh"]).blacklist()
        except TokenError:
            pass
        audit("auth.logout", actor=request.user, target=request.user, request=request)
        return Response({"message": "Signed out."})


@extend_schema(tags=["Auth"], request=EmailOnlySerializer, responses={200: dict})
class ForgotPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = "otp"

    def post(self, request):
        s = EmailOnlySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        request_password_reset(email=s.validated_data["email"], role=User.Role.CUSTOMER, request=request)
        return Response({"message": "If an account exists for that email, a reset link has been sent."})


@extend_schema(tags=["Auth"], request=PasswordResetSerializer, responses={200: dict})
class ResetPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = "auth"

    def post(self, request):
        s = PasswordResetSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        reset_password(
            token=s.validated_data["token"],
            new_password=s.validated_data["password"],
            expected_role=User.Role.CUSTOMER,
            request=request,
        )
        return Response({"message": "Password reset successfully."})


@extend_schema(tags=["Auth"], request=ChangePasswordSerializer, responses={200: dict})
class ChangePasswordView(APIView):
    permission_classes = [IsCustomer]

    def post(self, request):
        s = ChangePasswordSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        change_password(
            user=request.user,
            current_password=s.validated_data["current_password"],
            new_password=s.validated_data["new_password"],
            request=request,
        )
        return Response({"message": "Password changed successfully."})


@extend_schema(tags=["Profile"])
class MeView(APIView):
    permission_classes = [IsCustomer]

    @extend_schema(responses={200: UserSerializer})
    def get(self, request):
        return Response(UserSerializer(request.user).data)

    @extend_schema(request=UpdateMeSerializer, responses={200: UserSerializer})
    def patch(self, request):
        s = UpdateMeSerializer(instance=request.user, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        s.save()
        audit(
            "profile.updated",
            actor=request.user,
            target=request.user,
            metadata={"fields": list(s.validated_data.keys())},
            request=request,
        )
        return Response(UserSerializer(request.user).data)

    @extend_schema(request=CloseAccountSerializer, responses={200: dict})
    def delete(self, request):
        s = CloseAccountSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        close_customer_account(user=request.user, password=s.validated_data["password"], request=request)
        return Response({"message": "Account closed. Historical financial records are retained per policy."})


@extend_schema(tags=["Profile"], request=ProfileSetupSerializer, responses={200: UserSerializer})
class ProfileSetupView(APIView):
    permission_classes = [IsCustomer]

    def put(self, request):
        s = ProfileSetupSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        request.user.country = s.validated_data["country"]
        request.user.phone = s.validated_data["phone"]
        request.user.save(update_fields=["country", "phone", "updated_at"])
        audit("profile.country_phone_set", actor=request.user, target=request.user, metadata={"country": request.user.country}, request=request)
        return Response(UserSerializer(request.user).data)


@extend_schema(tags=["Profile"], request=ExpectedSalaryDateSerializer, responses={200: dict})
class ExpectedSalaryDateView(APIView):
    permission_classes = [IsCustomer]

    def put(self, request):
        s = ExpectedSalaryDateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        day = s.validated_data["expected_salary_day"]
        request.user.expected_salary_day = day
        request.user.save(update_fields=["expected_salary_day", "updated_at"])
        audit("profile.salary_date_set", actor=request.user, target=request.user, metadata={"day": day}, request=request)
        nxt = next_expected_salary_date(day)
        return Response(
            {
                "expected_salary_day": day,
                "next_expected_salary_date": nxt.isoformat() if nxt else None,
                "next_expected_split_date": nxt.isoformat() if nxt else None,
                "note": "Expected date is informational only and does not trigger an automatic split.",
            }
        )


@extend_schema(tags=["Profile"], responses={200: dict})
class OnboardingStatusView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        return Response(onboarding_status(request.user))


@extend_schema(tags=["Profile"], responses={200: dict})
class LimitsView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        return Response(limits_for_user(request.user))


@extend_schema(tags=["Profile"], responses={200: dict})
class DataExportView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        audit("account.data_exported", actor=request.user, target=request.user, request=request)
        return Response(export_user_data(request.user))
