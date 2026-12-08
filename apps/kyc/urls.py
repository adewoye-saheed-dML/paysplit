from django.urls import path

from apps.kyc import views

urlpatterns = [
    path("kyc", views.KycDetailView.as_view(), name="kyc-detail"),
    path("kyc/config", views.KycConfigView.as_view(), name="kyc-config"),
    path("kyc/identity", views.KycIdentityView.as_view(), name="kyc-identity"),
    path("kyc/liveness", views.KycLivenessView.as_view(), name="kyc-liveness"),
    path("webhooks/dojah", views.dojah_webhook, name="webhook-dojah"),
]
