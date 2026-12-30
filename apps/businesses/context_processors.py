"""Expose current tenant's businesses and active selection to all SaaS templates."""
from django.conf import settings
from apps.businesses.mixins import resolve_selected_business
from apps.businesses.models import Business

_SIDEBAR_TARGET_MAP = {
    ("dashboard", "visibility"): "visibility",
    ("dashboard", "visibility_index"): "visibility",
    ("prompts", "index"): "visibility_questions",
    ("prompts", "list"): "visibility_questions",
    ("prompts", "edit"): "visibility_questions",
    ("businesses", "competitors_index"): "visibility_competitors",
    ("businesses", "competitors"): "visibility_competitors",
    ("businesses", "competitor_edit"): "visibility_competitors",
    ("businesses", "competitor_create_index"): "competitor_create",
    ("businesses", "competitor_create"): "competitor_create",
    ("businesses", "detail"): "business_detail",
    ("businesses", "edit"): "business_detail",
    ("monitoring", "execution"): "visibility_schedule",
    ("monitoring", "history"): "visibility_schedule",
    ("monitoring", "run_detail"): "visibility_schedule",
    ("dashboard", "competitors"): "visibility_competitors",
    ("dashboard", "citations"): "visibility_sources",
    ("reports", "list"): "reports",
    ("reports", "detail"): "reports",
    ("growth", "plan"): "growth_plan",
    ("growth", "overview"): "growth_plan",
    ("growth", "assistant"): "growth_assistant",
    ("growth", "targets"): "growth_plan",
    ("growth", "roadmap"): "growth_plan",
    ("growth", "tasks"): "growth_plan",
    ("growth", "task_detail"): "growth_plan",
    ("growth", "progress"): "growth_progress",
    ("google_integrations", "connections"): "google_connections",
    ("google_integrations", "gsc_dashboard"): "gsc_dashboard",
    ("google_integrations", "gbp_dashboard"): "gbp_dashboard",
}


def active_businesses(request):
    from apps.monitoring.models import AIProviderSetting

    try:
        rows = {r.provider: r.is_enabled for r in AIProviderSetting.objects.all()}
        enabled_providers = [p for p in ("gemini", "openai") if rows.get(p, p == "gemini")]
    except Exception:
        enabled_providers = ["gemini"]
    name_map = {"gemini": "Google Gemini", "openai": "OpenAI"}
    provider_labels = " & ".join(name_map[p] for p in enabled_providers) if enabled_providers else "AI Providers"

    base_ctx = {
        "ai_provider_mode": getattr(settings, "AI_PROVIDER_MODE", "mock"),
        "enabled_ai_providers": enabled_providers,
        "enabled_ai_provider_names": provider_labels,
        "gbp_ready": False,
        "has_gbp_mapping": False,
        "show_gbp_nav": False,
        "pending_access_requests_count": 0,
    }
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return base_ctx
    businesses = list(Business.objects.filter(owner=request.user).order_by("name", "id"))
    selected = resolve_selected_business(request)
    match = getattr(request, "resolver_match", None)
    sidebar_target = (
        _SIDEBAR_TARGET_MAP.get((match.app_name, match.url_name), "overview")
        if match
        else "overview"
    )
    if sidebar_target == "visibility":
        tab = (request.GET.get("tab") or "questions").strip().lower()
        if tab in ("questions", "competitors", "sources", "schedule"):
            sidebar_target = f"visibility_{tab}"

    gbp_ready = False
    has_gbp_mapping = False
    try:
        from apps.google_integrations.models import BusinessProfileLocationMapping
        from apps.google_integrations.services.oauth_service import get_integration_config

        gbp_ready = get_integration_config().is_gbp_ready()
        if selected is not None:
            has_gbp_mapping = BusinessProfileLocationMapping.objects.filter(business=selected, is_active=True).exists()
    except Exception:
        pass

    pending_access_requests_count = 0
    if getattr(request.user, "is_admin_role", False):
        try:
            from apps.accounts.models import AccessRequest

            pending_access_requests_count = AccessRequest.objects.filter(status=AccessRequest.STATUS_PENDING).count()
        except Exception:
            pass

    return {
        **base_ctx,
        "tenant_businesses": businesses,
        "selected_business": selected,
        "sidebar_switch_target": sidebar_target,
        "gbp_ready": gbp_ready,
        "has_gbp_mapping": has_gbp_mapping,
        "show_gbp_nav": bool(gbp_ready or has_gbp_mapping),
        "pending_access_requests_count": pending_access_requests_count,
    }
