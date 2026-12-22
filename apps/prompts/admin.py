from django.contrib import admin
from apps.prompts.models import GeoPrompt, PromptSetVersion


@admin.register(GeoPrompt)
class GeoPromptAdmin(admin.ModelAdmin):
    list_display = ("question_text", "business", "category", "source", "is_active")
    list_filter = ("category", "source", "is_active")
    search_fields = ("question_text", "business__name")


@admin.register(PromptSetVersion)
class PromptSetVersionAdmin(admin.ModelAdmin):
    list_display = ("business", "version_number", "label", "is_approved", "is_current", "approved_at")
    list_filter = ("is_approved", "is_current")
