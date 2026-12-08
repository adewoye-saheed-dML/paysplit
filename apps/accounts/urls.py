from django.urls import path

from apps.accounts import views

urlpatterns = [
    path("auth/register", views.RegisterView.as_view(), name="auth-register"),
    path("auth/verify-email", views.VerifyEmailView.as_view(), name="auth-verify-email"),
    path("auth/resend-verification", views.ResendVerificationView.as_view(), name="auth-resend-verification"),
    path("auth/login", views.LoginView.as_view(), name="auth-login"),
    path("auth/token/refresh", views.RefreshView.as_view(), name="auth-token-refresh"),
    path("auth/logout", views.LogoutView.as_view(), name="auth-logout"),
    path("auth/password/forgot", views.ForgotPasswordView.as_view(), name="auth-password-forgot"),
    path("auth/password/reset", views.ResetPasswordView.as_view(), name="auth-password-reset"),
    path("auth/password/change", views.ChangePasswordView.as_view(), name="auth-password-change"),
    path("me", views.MeView.as_view(), name="me"),
    path("me/profile", views.ProfileSetupView.as_view(), name="me-profile"),
    path("me/salary-date", views.ExpectedSalaryDateView.as_view(), name="me-salary-date"),
    path("me/onboarding", views.OnboardingStatusView.as_view(), name="me-onboarding"),
    path("me/limits", views.LimitsView.as_view(), name="me-limits"),
    path("me/export", views.DataExportView.as_view(), name="me-export"),
]
