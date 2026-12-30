"""Customer Portal views for Google Search Console & Google Business Profile integrations.

Strict guarantees:
- All views decorated with `@customer_required`.
- Every business lookup uses `get_tenant_business` / `resolve_validated_post_business`.
- Never exposes OAuth tokens or client secrets in templates or JavaScript.
- Search Console & Business Profile syncs never consume AI Answer Credits.
"""
from __future__ import annotations

from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.accounts.permissions import customer_required
from apps.businesses.mixins import (
    get_tenant_business,
    resolve_selected_business,
    resolve_validated_post_business,
)
from apps.google_integrations.models import (
    BusinessProfileLocationMapping,
    GoogleOAuthConnection,
    GoogleSyncLog,
    SearchConsolePropertyMapping,
)
from apps.google_integrations.services.gbp_sync_service import (
    connect_business_gbp_location,
    get_gbp_dashboard_summary,
    list_customer_gbp_locations,
    sync_business_gbp,
)
from apps.google_integrations.services.gsc_sync_service import (
    connect_business_gsc_property,
    get_gsc_dashboard_summary,
    list_customer_gsc_properties,
    sync_business_gsc,
)
from apps.google_integrations.services.oauth_service import (
    complete_oauth_callback,
    disconnect_business_service,
    get_integration_config,
    start_oauth_flow,
)
from apps.subscriptions.services import get_client_ip
from config.rate_limit import check_rate_limit
from integrations.google_oauth import GoogleAPIError, GoogleOAuthError, GoogleOAuthRevokedError


@customer_required
def connections_index(request):
    business = resolve_selected_business(request)
    if business:
        return redirect("google_integrations:connections", business_id=business.id)
    return redirect("businesses:list")


@customer_required
def gsc_dashboard_index(request):
    business = resolve_selected_business(request)
    if business:
        return redirect("google_integrations:gsc_dashboard", business_id=business.id)
    return redirect("businesses:list")


@customer_required
def gbp_dashboard_index(request):
    business = resolve_selected_business(request)
    if business:
        return redirect("google_integrations:gbp_dashboard", business_id=business.id)
    return redirect("businesses:list")


@customer_required
def connections(request, business_id: int):
    """Unified Google Integrations connection cards for the selected business."""
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    cfg = get_integration_config()

    gsc_mapping = (
        SearchConsolePropertyMapping.objects.select_related("connection")
        .filter(business=business)
        .first()
    )
    gbp_mapping = (
        BusinessProfileLocationMapping.objects.select_related("connection")
        .filter(business=business)
        .first()
    )
    gsc_conn = (
        GoogleOAuthConnection.objects.filter(
            customer=request.user,
            service_type=GoogleOAuthConnection.SERVICE_GSC,
            status=GoogleOAuthConnection.STATUS_CONNECTED,
        ).first()
    )
    gbp_conn = (
        GoogleOAuthConnection.objects.filter(
            customer=request.user,
            service_type=GoogleOAuthConnection.SERVICE_GBP,
            status=GoogleOAuthConnection.STATUS_CONNECTED,
        ).first()
    )
    recent_syncs = list(
        GoogleSyncLog.objects.filter(customer=request.user, business=business).order_by("-started_at")[:10]
    )

    return render(
        request,
        "google_integrations/connections.html",
        {
            "business": business,
            "cfg": cfg,
            "gsc_ready": cfg.is_gsc_ready(),
            "gsc_issues": cfg.gsc_readiness_issues(),
            "gbp_ready": cfg.is_gbp_ready(),
            "gbp_issues": cfg.gbp_readiness_issues(),
            "gsc_mapping": gsc_mapping,
            "gbp_mapping": gbp_mapping,
            "gsc_connection": gsc_conn,
            "gbp_connection": gbp_conn,
            "recent_syncs": recent_syncs,
        },
    )


@customer_required
@require_POST
def oauth_start(request, service_type: str, business_id: int):
    """Initiate customer-specific Google OAuth 2.0 flow."""
    business = resolve_validated_post_business(request, business_id)
    if service_type not in (GoogleOAuthConnection.SERVICE_GSC, GoogleOAuthConnection.SERVICE_GBP):
        messages.error(request, "Unsupported Google integration.")
        return redirect("google_integrations:connections", business_id=business.id)

    try:
        auth_url = start_oauth_flow(
            request,
            customer=request.user,
            business=business,
            service_type=service_type,
            redirect_after=reverse(
                "google_integrations:gsc_select_property"
                if service_type == GoogleOAuthConnection.SERVICE_GSC
                else "google_integrations:gbp_select_location",
                args=[business.id],
            ),
            ip_address=get_client_ip(request),
        )
    except GoogleOAuthError as exc:
        messages.error(request, str(exc))
        return redirect("google_integrations:connections", business_id=business.id)

    return redirect(auth_url)


@customer_required
def oauth_callback(request, service_type: str):
    """Validate OAuth state, exchange authorization code & redirect to property/location selector."""
    fallback_biz = resolve_selected_business(request)
    fallback_url = (
        reverse("google_integrations:connections", args=[fallback_biz.id])
        if fallback_biz
        else reverse("dashboard:overview")
    )
    try:
        conn, state_obj = complete_oauth_callback(
            request,
            customer=request.user,
            service_type=service_type,
            ip_address=get_client_ip(request),
        )
    except GoogleAPIError as exc:
        messages.error(request, str(exc))
        return redirect(fallback_url)

    biz = state_obj.business or fallback_biz
    if not biz or biz.owner_id != request.user.id:
        messages.success(request, "Google account connected. Select a business to map a property or location.")
        return redirect(fallback_url)

    request.session[f"google_pending_conn_{service_type}"] = conn.id
    if service_type == GoogleOAuthConnection.SERVICE_GSC:
        messages.success(request, "Google Search Console authorized. Select the property matching your business website.")
        return redirect("google_integrations:gsc_select_property", business_id=biz.id)
    messages.success(request, "Google Business Profile authorized. Select your business location below.")
    return redirect("google_integrations:gbp_select_location", business_id=biz.id)


@customer_required
def gsc_select_property(request, business_id: int):
    """List verified Search Console properties accessible by the customer and map one to this business."""
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    if not get_integration_config().is_gsc_ready():
        messages.error(request, "Google Search Console integration is currently disabled by your administrator.")
        return redirect("google_integrations:connections", business_id=business.id)

    pending_id = request.session.get("google_pending_conn_gsc")
    conn_qs = GoogleOAuthConnection.objects.filter(
        customer=request.user,
        service_type=GoogleOAuthConnection.SERVICE_GSC,
        status=GoogleOAuthConnection.STATUS_CONNECTED,
    )
    conn = conn_qs.filter(pk=pending_id).first() if pending_id else conn_qs.first()
    if conn is None:
        messages.warning(request, "Please connect your Google Search Console account first.")
        return redirect("google_integrations:connections", business_id=business.id)

    if request.method == "POST":
        business = resolve_validated_post_business(request, business_id)
        site_url = (request.POST.get("site_url") or "").strip()
        allow_mismatch = request.POST.get("confirm_mismatch") == "1"
        try:
            mapping = connect_business_gsc_property(
                customer=request.user,
                business=business,
                connection=conn,
                site_url=site_url,
                allow_mismatch=allow_mismatch,
                ip_address=get_client_ip(request),
            )
            request.session.pop("google_pending_conn_gsc", None)
            messages.success(
                request,
                f"Connected Search Console property '{mapping.site_url}' to '{business.name}'. You can now sync performance data.",
            )
            return redirect("google_integrations:gsc_dashboard", business_id=business.id)
        except (ValueError, PermissionError, GoogleAPIError) as exc:
            messages.error(request, str(exc))

    properties = []
    fetch_error = ""
    try:
        from integrations.google_search_console import validate_property_against_business

        raw_props = list_customer_gsc_properties(conn)
        for p in raw_props:
            is_match, status, explanation = validate_property_against_business(
                p["site_url"], business.normalized_domain
            )
            properties.append(
                {
                    **p,
                    "is_match": is_match,
                    "match_status": status,
                    "match_explanation": explanation,
                }
            )
        properties.sort(key=lambda x: (not x["is_verified"], not x["is_match"], x["site_url"]))
    except GoogleOAuthRevokedError as exc:
        fetch_error = str(exc)
    except GoogleAPIError as exc:
        fetch_error = str(exc)

    return render(
        request,
        "google_integrations/select_gsc_property.html",
        {
            "business": business,
            "connection": conn,
            "properties": properties,
            "fetch_error": fetch_error,
        },
    )


@customer_required
@require_POST
def gsc_sync(request, business_id: int):
    """Trigger an incremental Search Console sync (zero AI Answer Credits consumed)."""
    business = resolve_validated_post_business(request, business_id)
    if not get_integration_config().is_gsc_ready():
        messages.error(request, "Google Search Console sync is currently paused while the integration is disabled.")
        return redirect("google_integrations:connections", business_id=business.id)
    ok_rl, retry_after = check_rate_limit("gsc_sync", f"{request.user.id}:{business.id}", limit=10, window_seconds=3600)
    if not ok_rl:
        mins = max(1, (retry_after + 59) // 60)
        messages.warning(request, f"Sync cooldown active. Please retry in about {mins} minute(s).")
        return redirect("google_integrations:gsc_dashboard", business_id=business.id)

    try:
        sync_log = sync_business_gsc(business)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("google_integrations:connections", business_id=business.id)

    if sync_log.status == GoogleSyncLog.STATUS_SUCCESS:
        messages.success(request, f"Google Search Console synced successfully ({sync_log.rows_synced} rows, 0 AI credits used).")
    elif sync_log.status == GoogleSyncLog.STATUS_PARTIAL:
        messages.warning(request, f"Partial Search Console sync completed with warnings: {sync_log.error_message}")
    else:
        messages.error(request, f"Search Console sync {sync_log.get_status_display()}: {sync_log.error_message}")
    return redirect("google_integrations:gsc_dashboard", business_id=business.id)


@customer_required
@require_POST
def gsc_disconnect(request, business_id: int):
    """Disconnect Search Console property mapping and optionally delete synced data."""
    business = resolve_validated_post_business(request, business_id)
    delete_data = request.POST.get("delete_synced_data", "1") == "1"
    res = disconnect_business_service(
        customer=request.user,
        business=business,
        service_type=GoogleOAuthConnection.SERVICE_GSC,
        delete_synced_data=delete_data,
        ip_address=get_client_ip(request),
    )
    if res["disconnected"]:
        messages.success(
            request,
            f"Disconnected Google Search Console from '{business.name}'."
            + (f" Removed {res['deleted_metrics']} stored metric row(s)." if delete_data else ""),
        )
    return redirect("google_integrations:connections", business_id=business.id)


@customer_required
def gsc_dashboard(request, business_id: int):
    """Google Search Performance dashboard separating Organic Search vs AI Overviews & AI Mode."""
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    summary = get_gsc_dashboard_summary(business)
    cfg = get_integration_config()
    chart_payload = {
        "organic_labels": [r["label"] for r in summary["organic"]["daily"]] if summary["connected"] else [],
        "organic_clicks": [r["clicks"] for r in summary["organic"]["daily"]] if summary["connected"] else [],
        "organic_impressions": [r["impressions"] for r in summary["organic"]["daily"]] if summary["connected"] else [],
        "genai_labels": [r["label"] for r in summary["generative_ai"]["daily"]] if summary["connected"] else [],
        "genai_clicks": [r["clicks"] for r in summary["generative_ai"]["daily"]] if summary["connected"] else [],
        "genai_impressions": [r["impressions"] for r in summary["generative_ai"]["daily"]] if summary["connected"] else [],
    }
    return render(
        request,
        "google_integrations/gsc_dashboard.html",
        {
            "business": business,
            "summary": summary,
            "gsc_ready": cfg.is_gsc_ready(),
            "gsc_issues": cfg.gsc_readiness_issues(),
            "chart_payload": chart_payload,
        },
    )


@customer_required
def gbp_select_location(request, business_id: int):
    """List authorized GBP accounts & locations and map one read-only location to this business."""
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    if not get_integration_config().is_gbp_ready():
        messages.error(request, "Google Business Profile API access is pending approval or currently disabled.")
        return redirect("google_integrations:connections", business_id=business.id)

    pending_id = request.session.get("google_pending_conn_gbp")
    conn_qs = GoogleOAuthConnection.objects.filter(
        customer=request.user,
        service_type=GoogleOAuthConnection.SERVICE_GBP,
        status=GoogleOAuthConnection.STATUS_CONNECTED,
    )
    conn = conn_qs.filter(pk=pending_id).first() if pending_id else conn_qs.first()
    if conn is None:
        messages.warning(request, "Please connect your Google Business Profile account first.")
        return redirect("google_integrations:connections", business_id=business.id)

    if request.method == "POST":
        business = resolve_validated_post_business(request, business_id)
        choice = (request.POST.get("location_choice") or "").strip()
        if "|" not in choice:
            messages.error(request, "Please select a Business Profile location.")
        else:
            account_name, location_name = choice.split("|", 1)
            try:
                mapping = connect_business_gbp_location(
                    customer=request.user,
                    business=business,
                    connection=conn,
                    account_name=account_name,
                    location_name=location_name,
                    ip_address=get_client_ip(request),
                )
                request.session.pop("google_pending_conn_gbp", None)
                messages.success(
                    request,
                    f"Connected Business Profile location '{mapping.location_title or mapping.location_name}' (read-only) to '{business.name}'.",
                )
                return redirect("google_integrations:gbp_dashboard", business_id=business.id)
            except (ValueError, PermissionError, GoogleAPIError) as exc:
                messages.error(request, str(exc))

    grouped_locations = []
    fetch_error = ""
    try:
        grouped_locations = list_customer_gbp_locations(conn)
    except GoogleAPIError as exc:
        fetch_error = str(exc)

    return render(
        request,
        "google_integrations/select_gbp_location.html",
        {
            "business": business,
            "connection": conn,
            "grouped_locations": grouped_locations,
            "fetch_error": fetch_error,
        },
    )


@customer_required
@require_POST
def gbp_sync(request, business_id: int):
    """Trigger a read-only GBP sync (zero AI Answer Credits consumed)."""
    business = resolve_validated_post_business(request, business_id)
    if not get_integration_config().is_gbp_ready():
        messages.error(request, "Google Business Profile sync is paused while API approval is pending or disabled.")
        return redirect("google_integrations:connections", business_id=business.id)
    ok_rl, retry_after = check_rate_limit("gbp_sync", f"{request.user.id}:{business.id}", limit=10, window_seconds=3600)
    if not ok_rl:
        mins = max(1, (retry_after + 59) // 60)
        messages.warning(request, f"Sync cooldown active. Please retry in about {mins} minute(s).")
        return redirect("google_integrations:gbp_dashboard", business_id=business.id)

    try:
        sync_log = sync_business_gbp(business)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("google_integrations:connections", business_id=business.id)

    if sync_log.status == GoogleSyncLog.STATUS_SUCCESS:
        messages.success(request, f"Google Business Profile synced successfully ({sync_log.rows_synced} rows, 0 AI credits used).")
    elif sync_log.status == GoogleSyncLog.STATUS_PARTIAL:
        messages.warning(request, f"Partial Business Profile sync completed with warnings: {sync_log.error_message}")
    else:
        messages.error(request, f"Business Profile sync {sync_log.get_status_display()}: {sync_log.error_message}")
    return redirect("google_integrations:gbp_dashboard", business_id=business.id)


@customer_required
@require_POST
def gbp_disconnect(request, business_id: int):
    """Disconnect GBP location mapping and optionally delete synced local metrics."""
    business = resolve_validated_post_business(request, business_id)
    delete_data = request.POST.get("delete_synced_data", "1") == "1"
    res = disconnect_business_service(
        customer=request.user,
        business=business,
        service_type=GoogleOAuthConnection.SERVICE_GBP,
        delete_synced_data=delete_data,
        ip_address=get_client_ip(request),
    )
    if res["disconnected"]:
        messages.success(
            request,
            f"Disconnected Google Business Profile from '{business.name}'."
            + (f" Removed {res['deleted_metrics']} stored metric row(s)." if delete_data else ""),
        )
    return redirect("google_integrations:connections", business_id=business.id)


@customer_required
def gbp_dashboard(request, business_id: int):
    """Local Business Performance dashboard (read-only Google Business Profile data)."""
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    summary = get_gbp_dashboard_summary(business)
    cfg = get_integration_config()
    chart_payload = {
        "labels": [r["label"] for r in summary["daily_series"]] if summary["connected"] else [],
        "impressions": [r["impressions"] for r in summary["daily_series"]] if summary["connected"] else [],
        "website_clicks": [r["website_clicks"] for r in summary["daily_series"]] if summary["connected"] else [],
        "call_clicks": [r["call_clicks"] for r in summary["daily_series"]] if summary["connected"] else [],
        "direction_requests": [r["direction_requests"] for r in summary["daily_series"]] if summary["connected"] else [],
    }
    return render(
        request,
        "google_integrations/gbp_dashboard.html",
        {
            "business": business,
            "summary": summary,
            "cfg": cfg,
            "gbp_ready": cfg.is_gbp_ready(),
            "gbp_issues": cfg.gbp_readiness_issues(),
            "chart_payload": chart_payload,
        },
    )
