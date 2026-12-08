from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView

from apps.core.cron import cron_tick_view
from apps.core.health import live, ready

api_v1_patterns = [
    path("", include("apps.accounts.urls")),
    path("", include("apps.kyc.urls")),
    path("", include("apps.payments.urls")),
    path("", include("apps.wallets.urls")),
    path("", include("apps.beneficiaries.urls")),
    path("", include("apps.splits.urls")),
    path("", include("apps.transactions.urls")),
    path("", include("apps.notifications.urls")),
    path("", include("apps.adminpanel.urls")),
    path("internal/cron/tick", cron_tick_view, name="internal-cron-tick"),
]

urlpatterns = [
    path(settings.ADMIN_URL, admin.site.urls),
    path("health/live", live, name="health-live"),
    path("health/ready", ready, name="health-ready"),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
    path("api/v1/", include(api_v1_patterns)),
]
