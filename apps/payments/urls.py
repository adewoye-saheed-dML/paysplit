from django.urls import path

from apps.payments import views

urlpatterns = [
    path("salary-account", views.SalaryAccountDetailView.as_view(), name="salary-account-detail"),
    path("salary-account/provision", views.SalaryAccountProvisionView.as_view(), name="salary-account-provision"),
    path("webhooks/paystack", views.paystack_webhook, name="webhook-paystack"),
]
