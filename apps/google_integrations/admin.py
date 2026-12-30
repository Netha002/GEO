from django.contrib import admin
from apps.google_integrations.models import (
    BusinessProfileDailyMetric,
    BusinessProfileKeywordMetric,
    BusinessProfileLocationMapping,
    GoogleIntegrationAuditLog,
    GoogleIntegrationConfig,
    GoogleOAuthConnection,
    GoogleSyncLog,
    SearchConsoleDailyMetric,
    SearchConsoleDimensionRow,
    SearchConsolePropertyMapping,
)


@admin.register(GoogleIntegrationConfig)
class GoogleIntegrationConfigAdmin(admin.ModelAdmin):
    list_display = ("gsc_enabled", "gbp_enabled", "gbp_approval_status", "updated_at")
    exclude = ("encrypted_oauth_client_secret",)


@admin.register(GoogleOAuthConnection)
class GoogleOAuthConnectionAdmin(admin.ModelAdmin):
    list_display = ("id", "customer", "service_type", "account_label", "status", "connected_at")
    list_filter = ("service_type", "status")
    exclude = ("encrypted_access_token", "encrypted_refresh_token")


@admin.register(GoogleIntegrationAuditLog)
class GoogleIntegrationAuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "service_type", "event_type", "status", "customer", "business")
    list_filter = ("service_type", "event_type", "status")
    readonly_fields = ("created_at",)


@admin.register(GoogleSyncLog)
class GoogleSyncLogAdmin(admin.ModelAdmin):
    list_display = ("started_at", "service_type", "business", "status", "api_calls_count", "rows_synced")
    list_filter = ("service_type", "status")


admin.site.register(SearchConsolePropertyMapping)
admin.site.register(SearchConsoleDailyMetric)
admin.site.register(SearchConsoleDimensionRow)
admin.site.register(BusinessProfileLocationMapping)
admin.site.register(BusinessProfileDailyMetric)
admin.site.register(BusinessProfileKeywordMetric)
