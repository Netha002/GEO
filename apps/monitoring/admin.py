from django.contrib import admin
from apps.monitoring.models import (
    AIProviderSetting,
    AIResponse,
    APIUsageLog,
    BrandMention,
    Citation,
    MonitoringRun,
    MonitoringSchedule,
    ProviderExecution,
    WeeklyMetric,
)

admin.site.register(MonitoringSchedule)
admin.site.register(AIResponse)


@admin.register(MonitoringRun)
class MonitoringRunAdmin(admin.ModelAdmin):
    list_display = ("id", "business", "trigger_type", "status", "planned_executions", "completed_executions", "failed_executions", "started_at")
    list_filter = ("trigger_type", "status", "is_demo_data")


@admin.register(ProviderExecution)
class ProviderExecutionAdmin(admin.ModelAdmin):
    list_display = ("id", "monitoring_run", "platform", "model_identifier", "status", "search_executed", "executed_at")
    list_filter = ("platform", "status", "search_executed")


@admin.register(Citation)
class CitationAdmin(admin.ModelAdmin):
    list_display = ("normalized_domain", "classification", "platform", "monitoring_run", "cited_at")
    list_filter = ("classification", "platform")


@admin.register(BrandMention)
class BrandMentionAdmin(admin.ModelAdmin):
    list_display = ("brand_name", "entity_type", "sentiment", "position", "platform", "monitoring_run")
    list_filter = ("entity_type", "sentiment", "platform")


@admin.register(WeeklyMetric)
class WeeklyMetricAdmin(admin.ModelAdmin):
    list_display = ("business", "platform", "week_start", "brand_mention_rate", "website_citation_rate", "recommendation_rate", "valid_responses")
    list_filter = ("platform", "methodology_version")


@admin.register(APIUsageLog)
class APIUsageLogAdmin(admin.ModelAdmin):
    list_display = ("business", "platform", "model_identifier", "status", "total_tokens", "search_calls", "is_mock", "logged_at")
    list_filter = ("platform", "status", "is_mock")


@admin.register(AIProviderSetting)
class AIProviderSettingAdmin(admin.ModelAdmin):
    list_display = ("provider", "is_enabled", "updated_by", "updated_at")
    list_filter = ("is_enabled",)
    readonly_fields = ("provider", "updated_by", "updated_at")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
