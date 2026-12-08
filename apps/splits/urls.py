from django.urls import path

from apps.splits import views

urlpatterns = [
    path("split-rules", views.SplitRuleListCreateView.as_view(), name="split-rules-list-create"),
    path("split-rules/<uuid:rule_id>", views.SplitRuleDetailView.as_view(), name="split-rules-detail"),
    path("split-rules/<uuid:rule_id>/activate", views.SplitRuleActivateView.as_view(), name="split-rules-activate"),
    path("split-rules/<uuid:rule_id>/resume", views.SplitRuleActivateView.as_view(), name="split-rules-resume"),
    path("split-rules/<uuid:rule_id>/pause", views.SplitRulePauseView.as_view(), name="split-rules-pause"),
    path("split-rules/<uuid:rule_id>/executions", views.SplitRuleExecutionsView.as_view(), name="split-rules-executions"),
    path("splits/next", views.SplitNextView.as_view(), name="splits-next"),
    path("splits/preview", views.SplitPreviewView.as_view(), name="splits-preview"),
    path("splits/run-now", views.SplitRunNowView.as_view(), name="splits-run-now"),
    path("splits/executions", views.SplitExecutionListView.as_view(), name="splits-executions-list"),
    path("splits/executions/<uuid:execution_id>", views.SplitExecutionDetailView.as_view(), name="splits-executions-detail"),
]
