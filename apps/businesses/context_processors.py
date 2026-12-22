"""Expose current tenant's businesses and active selection to all SaaS templates."""
from django.conf import settings
from apps.businesses.mixins import resolve_selected_business
from apps.businesses.models import Business


def active_businesses(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {"ai_provider_mode": getattr(settings, "AI_PROVIDER_MODE", "mock")}
    businesses = list(Business.objects.filter(owner=request.user).order_by("name"))
    selected = resolve_selected_business(request)
    return {
        "tenant_businesses": businesses,
        "selected_business": selected,
        "ai_provider_mode": getattr(settings, "AI_PROVIDER_MODE", "mock"),
    }
