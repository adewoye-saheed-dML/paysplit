from django.urls import path

from apps.beneficiaries import views

urlpatterns = [
    path("banks", views.BankListView.as_view(), name="banks-list"),
    path("banks/resolve", views.BankResolveView.as_view(), name="banks-resolve"),
    path("beneficiaries", views.BeneficiaryListCreateView.as_view(), name="beneficiaries-list-create"),
    path("beneficiaries/<uuid:beneficiary_id>", views.BeneficiaryDetailView.as_view(), name="beneficiaries-detail"),
    path(
        "beneficiaries/<uuid:beneficiary_id>/transfers",
        views.BeneficiaryTransfersView.as_view(),
        name="beneficiaries-transfers",
    ),
]
