from django.urls import path

from apps.wallets import views

urlpatterns = [
    path("wallets", views.WalletListCreateView.as_view(), name="wallets-list-create"),
    path("wallets/<uuid:wallet_id>", views.WalletDetailView.as_view(), name="wallets-detail"),
    path("wallets/<uuid:wallet_id>/transactions", views.WalletTransactionsView.as_view(), name="wallets-transactions"),
    path(
        "wallets/<uuid:wallet_id>/move-to-salary/preview",
        views.WalletMoveToSalaryPreviewView.as_view(),
        name="wallets-move-preview",
    ),
    path(
        "wallets/<uuid:wallet_id>/move-to-salary",
        views.WalletMoveToSalaryView.as_view(),
        name="wallets-move-to-salary",
    ),
]
