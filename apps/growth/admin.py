from django.contrib import admin
from apps.growth.models import (
    GrowthAssistantMessage,
    GrowthAssistantThread,
    GrowthRoadmap,
    GrowthTarget,
    GrowthTask,
    TaskContentDraft,
)

admin.site.register(GrowthAssistantThread)
admin.site.register(GrowthAssistantMessage)
admin.site.register(GrowthTarget)
admin.site.register(GrowthRoadmap)
admin.site.register(GrowthTask)
admin.site.register(TaskContentDraft)
