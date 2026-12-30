"""Admin Portal oversight for Google OAuth, Search Console & Business Profile integrations.

Strict privacy rule:
- Admin configures OAuth credentials, global toggles, GBP approval readiness, and monitors
  aggregate sync health / failures only.
- Admin NEVER views customer Search Console queries, URLs, clicks/impressions, or
  customer Google Business Profile metrics/keywords.
"""
from __future__ import annotations

from datetime import timedelta

from django.contrib import messages
from django.db.models import Sum
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from apps.accounts.permissions import admin_required
from apps.google_integrations.models import (
    BusinessProfileLocationMapping,
    GoogleIntegrationAuditLog,
    GoogleIntegrationConfig,
    GoogleOAuthConnection,
    GoogleSyncLog,
    SearchConsolePropertyMapping,
)
from apps.google_integrations.services.oauth_service import get_integration_config
from apps.subscriptions.services import get_client_ip, log_admin_action


@admin_required
def google_integrations_settings(request):
    """Manage Google OAuth settings, global toggles, GBP approval status & view aggregate health."""
    cfg = get_integration_config(for_update=False)

    if request.method == "POST":
        cfg_locked = get_integration_config(for_update=True)
        prev = {
            "gsc_enabled": cfg_locked.gsc_enabled,
            "gbp_enabled": cfg_locked.gbp_enabled,
            "gbp_approval_status": cfg_locked.gbp_approval_status,
            "gbp_cloud_project_id": cfg_locked.gbp_cloud_project_id,
            "has_client_id": bool(cfg_locked.oauth_client_id),
            "has_client_secret": bool(cfg_locked.encrypted_oauth_client_secret),
        }

        cfg_locked.gsc_enabled = request.POST.get("gsc_enabled") == "on"
        cfg_locked.gbp_enabled = request.POST.get("gbp_enabled") == "on"
        cfg_locked.oauth_client_id = (request.POST.get("oauth_client_id") or "").strip()

        new_secret = (request.POST.get("oauth_client_secret") or "").strip()
        if new_secret:
            cfg_locked.set_client_secret(new_secret)
        elif request.POST.get("clear_client_secret") == "on":
            cfg_locked.clear_client_secret()

        cfg_locked.gbp_cloud_project_id = (request.POST.get("gbp_cloud_project_id") or "").strip()
        approval = (request.POST.get("gbp_approval_status") or cfg_locked.gbp_approval_status).strip()
        valid_approvals = {c[0] for c in GoogleIntegrationConfig.APPROVAL_STATUS_CHOICES}
        if approval in valid_approvals:
            cfg_locked.gbp_approval_status = approval
        cfg_locked.gbp_approval_notes = (request.POST.get("gbp_approval_notes") or "").strip()
        cfg_locked.gbp_prerequisite_verified_60d = request.POST.get("gbp_prerequisite_verified_60d") == "on"
        cfg_locked.gbp_prerequisite_website_listed = request.POST.get("gbp_prerequisite_website_listed") == "on"

        for field_name, min_v, max_v, default_v in (
            ("gsc_default_lookback_days", 1, 180, 28),
            ("gbp_default_lookback_days", 1, 180, 28),
            ("sync_cooldown_minutes", 5, 1440, 30),
        ):
            raw = (request.POST.get(field_name) or "").strip()
            if raw.isdigit():
                setattr(cfg_locked, field_name, max(min_v, min(max_v, int(raw))))
            else:
                setattr(cfg_locked, field_name, getattr(cfg_locked, field_name) or default_v)

        cfg_locked.updated_by = request.user
        cfg_locked.save()

        log_admin_action(
            actor=request.user,
            action="google_integrations.updated",
            target_type="GoogleIntegrationConfig",
            target_id=cfg_locked.id,
            target_label="Google Integrations Configuration",
            previous_values=prev,
            new_values={
                "gsc_enabled": cfg_locked.gsc_enabled,
                "gbp_enabled": cfg_locked.gbp_enabled,
                "gbp_approval_status": cfg_locked.gbp_approval_status,
                "gbp_cloud_project_id": cfg_locked.gbp_cloud_project_id,
                "secret_updated": bool(new_secret),
            },
            ip_address=get_client_ip(request),
        )
        messages.success(request, "Saved Google integration settings.")
        return redirect("admin_portal:google_integrations")

    since_30d = timezone.now() - timedelta(days=30)
    syncs_30d = GoogleSyncLog.objects.filter(started_at__gte=since_30d)
    health = {
        "gsc_connections": GoogleOAuthConnection.objects.filter(
            service_type=GoogleOAuthConnection.SERVICE_GSC,
            status=GoogleOAuthConnection.STATUS_CONNECTED,
        ).count(),
        "gbp_connections": GoogleOAuthConnection.objects.filter(
            service_type=GoogleOAuthConnection.SERVICE_GBP,
            status=GoogleOAuthConnection.STATUS_CONNECTED,
        ).count(),
        "gsc_mappings": SearchConsolePropertyMapping.objects.filter(is_active=True).count(),
        "gbp_mappings": BusinessProfileLocationMapping.objects.filter(is_active=True).count(),
        "sync_success": syncs_30d.filter(status=GoogleSyncLog.STATUS_SUCCESS).count(),
        "sync_partial": syncs_30d.filter(status=GoogleSyncLog.STATUS_PARTIAL).count(),
        "sync_failed": syncs_30d.filter(status__in=[GoogleSyncLog.STATUS_FAILED, GoogleSyncLog.STATUS_REVOKED]).count(),
        "sync_rate_limited": syncs_30d.filter(status=GoogleSyncLog.STATUS_RATE_LIMITED).count(),
        "api_calls_30d": syncs_30d.aggregate(total=Sum("api_calls_count"))["total"] or 0,
    }

    recent_failures = list(
        GoogleSyncLog.objects.exclude(status=GoogleSyncLog.STATUS_SUCCESS)
        .select_related("customer", "business")
        .order_by("-started_at")[:20]
    )
    recent_audit = list(
        GoogleIntegrationAuditLog.objects.select_related("customer", "business")
        .order_by("-created_at")[:20]
    )

    gsc_callback_uri = request.build_absolute_uri(reverse("google_integrations:oauth_callback", args=["gsc"]))
    gbp_callback_uri = request.build_absolute_uri(reverse("google_integrations:oauth_callback", args=["gbp"]))

    return render(
        request,
        "admin_portal/google_integrations.html",
        {
            "cfg": cfg,
            "approval_choices": GoogleIntegrationConfig.APPROVAL_STATUS_CHOICES,
            "gsc_ready": cfg.is_gsc_ready(),
            "gsc_issues": cfg.gsc_readiness_issues(),
            "gbp_ready": cfg.is_gbp_ready(),
            "gbp_issues": cfg.gbp_readiness_issues(),
            "masked_secret": cfg.masked_client_secret_hint(),
            "health": health,
            "recent_failures": recent_failures,
            "recent_audit": recent_audit,
            "gsc_callback_uri": gsc_callback_uri,
            "gbp_callback_uri": gbp_callback_uri,
        },
    )
