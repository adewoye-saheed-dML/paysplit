from django.urls import path

from apps.transactions import views

urlpatterns = [
    path("dashboard", views.DashboardView.as_view(), name="dashboard"),
    path("transactions", views.TransactionListView.as_view(), name="transactions-list"),
    path("transactions/<str:reference>", views.TransactionDetailView.as_view(), name="transactions-detail"),
    path("transactions/<str:reference>/receipt", views.TransactionReceiptView.as_view(), name="transactions-receipt"),
    path("statements", views.StatementDownloadView.as_view(), name="statements-download"),
]
