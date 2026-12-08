from django.urls import path

from apps.adminpanel import views

urlpatterns = [
    path("admin/auth/login", views.AdminLoginView.as_view(), name="admin-auth-login"),
    path("admin/auth/password/forgot", views.AdminForgotPasswordView.as_view(), name="admin-auth-forgot"),
    path("admin/auth/password/reset", views.AdminResetPasswordView.as_view(), name="admin-auth-reset"),
    path("admin/me", views.AdminMeView.as_view(), name="admin-me"),
    path("admin/me/password", views.AdminChangePasswordView.as_view(), name="admin-me-password"),
    path("admin/stats", views.AdminStatsView.as_view(), name="admin-stats"),
    path("admin/users", views.AdminUserListView.as_view(), name="admin-users-list"),
    path("admin/users/<uuid:user_id>", views.AdminUserDetailView.as_view(), name="admin-users-detail"),
    path("admin/salary-transactions", views.AdminSalaryTransactionListView.as_view(), name="admin-salary-list"),
    path(
        "admin/salary-transactions/<uuid:payment_id>",
        views.AdminSalaryTransactionDetailView.as_view(),
        name="admin-salary-detail",
    ),
    path("admin/executions/<uuid:execution_id>", views.AdminExecutionDetailView.as_view(), name="admin-execution-detail"),
    path("admin/payin-runs/preview", views.AdminPayinPreviewView.as_view(), name="admin-payin-preview"),
    path("admin/payin-runs", views.AdminPayinRunListCreateView.as_view(), name="admin-payin-list-create"),
    path("admin/payin-runs/<uuid:run_id>", views.AdminPayinRunDetailView.as_view(), name="admin-payin-detail"),
    path(
        "admin/reconciliation-issues",
        views.AdminReconciliationIssueListView.as_view(),
        name="admin-recon-list",
    ),
    path(
        "admin/reconciliation-issues/<uuid:issue_id>/resolve",
        views.AdminReconciliationIssueResolveView.as_view(),
        name="admin-recon-resolve",
    ),
    path("admin/audit-logs", views.AdminAuditLogListView.as_view(), name="admin-audit-logs"),
]
