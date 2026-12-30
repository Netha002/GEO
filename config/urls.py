"""Root URL routing for GEO Intelligence Platform."""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("admin-portal/", include("apps.admin_portal.urls")),
    path("accounts/", include("apps.accounts.urls")),
    path("businesses/", include("apps.businesses.urls")),
    path("prompts/", include("apps.prompts.urls")),
    path("monitoring/", include("apps.monitoring.urls")),
    path("reports/", include("apps.reports.urls")),
    path("integrations/google/", include("apps.google_integrations.urls")),
    path("growth/", include("apps.growth.urls")),
    path("", include("apps.dashboard.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
