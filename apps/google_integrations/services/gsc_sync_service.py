"""Google Search Console property mapping, incremental organic + generativeAi sync & dashboard summaries.

Never consumes AI Answer Credits.
Never invents average position for `scope='generativeAi'`.
Never sends `dimensions=['query']` for `scope='generativeAi'`.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Optional

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.google_integrations.models import (
    GoogleOAuthConnection,
    GoogleSyncLog,
    SearchConsoleDailyMetric,
    SearchConsoleDimensionRow,
    SearchConsolePropertyMapping,
)
from apps.google_integrations.services.oauth_service import (
    get_integration_config,
    get_valid_access_token,
    log_google_audit,
)
from config.logging_utils import redact_secrets
from integrations.google_oauth import (
    GoogleAPIError,
    GoogleOAuthRevokedError,
    GooglePermissionError,
    GoogleRateLimitError,
)
from integrations.google_search_console import (
    list_sites,
    query_search_analytics,
    validate_property_against_business,
)

logger = logging.getLogger(__name__)


def _call_with_refresh(connection: GoogleOAuthConnection, fn):
    """Execute a Google API callable, retrying once after token refresh on HTTP 401."""
    token = get_valid_access_token(connection)
    try:
        return fn(token)
    except GoogleOAuthRevokedError:
        new_token = get_valid_access_token(connection, force_refresh=True)
        return fn(new_token)


def _require_gsc_ready() -> None:
    cfg = get_integration_config()
    if not cfg.is_gsc_ready():
        issues = cfg.gsc_readiness_issues()
        raise ValueError(
            issues[0] if issues else "Google Search Console integration is currently disabled."
        )


def list_customer_gsc_properties(connection: GoogleOAuthConnection) -> list[dict]:
    """Return authorized Search Console properties for a customer connection."""
    _require_gsc_ready()
    sites = _call_with_refresh(connection, lambda tok: list_sites(tok))
    enriched = []
    for s in sites:
        perm = s.get("permission_level") or ""
        enriched.append(
            {
                "site_url": s["site_url"],
                "permission_level": perm,
                "is_verified": perm != "siteUnverifiedUser",
            }
        )
    return enriched


def connect_business_gsc_property(
    *,
    customer,
    business,
    connection: GoogleOAuthConnection,
    site_url: str,
    allow_mismatch: bool = False,
    ip_address: Optional[str] = None,
) -> SearchConsolePropertyMapping:
    """Validate ownership, authorization & domain match, then map a GSC property to a business."""
    _require_gsc_ready()
    if business.owner_id != customer.id:
        raise PermissionError("You do not own this business.")
    if connection.customer_id != customer.id or connection.service_type != GoogleOAuthConnection.SERVICE_GSC:
        raise PermissionError("Invalid Google Search Console connection for this account.")

    clean_site = (site_url or "").strip()
    if not clean_site:
        raise ValueError("Please select a Search Console property.")

    # Verify the property is actually accessible under the customer's authorized Google account.
    authorized = list_customer_gsc_properties(connection)
    matched = next((p for p in authorized if p["site_url"] == clean_site), None)
    if matched is None:
        raise ValueError("The selected property is not accessible by your connected Google account.")
    if not matched["is_verified"]:
        raise ValueError("This Search Console property is unverified and cannot be connected.")

    is_match, match_status, explanation = validate_property_against_business(
        clean_site, business.normalized_domain
    )
    if not is_match and not allow_mismatch:
        raise ValueError(
            f"{explanation} Please select the property matching {business.normalized_domain} "
            "or confirm that you intentionally want to map a different domain."
        )
    final_match_status = match_status if is_match else SearchConsolePropertyMapping.MATCH_OVERRIDE

    mapping, _ = SearchConsolePropertyMapping.objects.update_or_create(
        business=business,
        defaults={
            "connection": connection,
            "site_url": clean_site,
            "permission_level": matched["permission_level"],
            "domain_match_status": final_match_status,
            "is_active": True,
            "last_sync_error": "",
        },
    )
    log_google_audit(
        service_type=GoogleOAuthConnection.SERVICE_GSC,
        event_type="property_mapped",
        customer=customer,
        business=business,
        message=f"Mapped Search Console property '{clean_site}' to '{business.name}'.",
        metadata={"site_url": clean_site, "match_status": final_match_status},
        ip_address=ip_address,
    )
    return mapping


def _compute_incremental_start(
    mapping: SearchConsolePropertyMapping,
    target_start: date,
    target_end: date,
    *,
    force_full: bool = False,
) -> date:
    """Avoid re-requesting already-stored historical dates; refresh only missing + last 3 days."""
    if force_full:
        return target_start
    existing_dates = set(
        SearchConsoleDailyMetric.objects.filter(
            mapping=mapping,
            scope=SearchConsoleDailyMetric.SCOPE_OVERALL,
            search_type="web",
            metric_date__gte=target_start,
            metric_date__lte=target_end,
        ).values_list("metric_date", flat=True)
    )
    if not existing_dates:
        return target_start

    # Refresh trailing 3-day window for Search Console late-arriving data.
    trailing_refresh = max(target_start, target_end - timedelta(days=2))
    cur = target_start
    while cur < trailing_refresh:
        if cur not in existing_dates:
            return cur
        cur += timedelta(days=1)
    return trailing_refresh


def _store_daily_rows(mapping, scope: str, search_type: str, rows: list[dict]) -> int:
    saved = 0
    for r in rows:
        keys = r.get("keys") or []
        if not keys:
            continue
        try:
            m_date = date.fromisoformat(keys[0])
        except ValueError:
            continue
        avg_pos = None if scope == SearchConsoleDailyMetric.SCOPE_GENAI else r.get("position")
        SearchConsoleDailyMetric.objects.update_or_create(
            business=mapping.business,
            mapping=mapping,
            metric_date=m_date,
            scope=scope,
            search_type=search_type,
            defaults={
                "clicks": r["clicks"],
                "impressions": r["impressions"],
                "ctr": r["ctr"],
                "avg_position": avg_pos,
            },
        )
        saved += 1
    return saved


def _store_dimension_rows(
    mapping,
    scope: str,
    search_type: str,
    dim_type: str,
    rows: list[dict],
    start_date: date,
    end_date: date,
    is_truncated: bool,
) -> int:
    with transaction.atomic():
        SearchConsoleDimensionRow.objects.filter(
            business=mapping.business,
            mapping=mapping,
            scope=scope,
            search_type=search_type,
            dimension_type=dim_type,
        ).delete()
        objs = []
        for r in rows:
            keys = r.get("keys") or []
            if not keys or not str(keys[0]).strip():
                continue
            avg_pos = None if scope == SearchConsoleDailyMetric.SCOPE_GENAI else r.get("position")
            objs.append(
                SearchConsoleDimensionRow(
                    business=mapping.business,
                    mapping=mapping,
                    scope=scope,
                    search_type=search_type,
                    dimension_type=dim_type,
                    dimension_value=str(keys[0])[:1000],
                    start_date=start_date,
                    end_date=end_date,
                    clicks=r["clicks"],
                    impressions=r["impressions"],
                    ctr=r["ctr"],
                    avg_position=avg_pos,
                    is_truncated=is_truncated,
                )
            )
        if objs:
            SearchConsoleDimensionRow.objects.bulk_create(objs)
        return len(objs)


def sync_business_gsc(
    business,
    *,
    days: Optional[int] = None,
    force_full: bool = False,
) -> GoogleSyncLog:
    """Incrementally sync Search Console Organic + Generative AI data for one business.

    Strictly does NOT consume AI Answer Credits.
    """
    _require_gsc_ready()
    mapping = SearchConsolePropertyMapping.objects.select_related("connection").filter(
        business=business, is_active=True
    ).first()
    if mapping is None:
        raise ValueError("No active Google Search Console property is mapped to this business.")
    if mapping.connection.status != GoogleOAuthConnection.STATUS_CONNECTED:
        raise ValueError(
            f"Google Search Console connection is {mapping.connection.get_status_display()}. Please reconnect."
        )

    cfg = get_integration_config()
    lookback = max(1, min(int(days or cfg.gsc_default_lookback_days or 28), 180))
    # Search Console typically has a ~2 day reporting delay.
    end_date = timezone.localdate() - timedelta(days=2)
    full_start = end_date - timedelta(days=lookback - 1)
    daily_start = _compute_incremental_start(mapping, full_start, end_date, force_full=force_full)

    sync_log = GoogleSyncLog.objects.create(
        customer=business.owner,
        business=business,
        service_type=GoogleOAuthConnection.SERVICE_GSC,
        status=GoogleSyncLog.STATUS_SUCCESS,
        date_start=full_start,
        date_end=end_date,
    )

    api_calls = 0
    rows_synced = 0
    warnings: list[str] = []
    any_error = False
    conn = mapping.connection

    def _query(dims, *, scope=None, search_type="web", start=full_start, limit=50):
        nonlocal api_calls
        api_calls += 1
        return _call_with_refresh(
            conn,
            lambda tok: query_search_analytics(
                tok,
                site_url=mapping.site_url,
                start_date=start,
                end_date=end_date,
                dimensions=dims,
                search_type=search_type,
                scope=scope,
                row_limit=limit,
            ),
        )

    try:
        # 1. Organic Search — Daily trend (incremental window)
        daily_res = _query(["date"], scope=None, search_type="web", start=daily_start, limit=250)
        rows_synced += _store_daily_rows(mapping, SearchConsoleDailyMetric.SCOPE_OVERALL, "web", daily_res["rows"])

        # 2. Organic Search — Top dimensions (queries, pages, countries, devices)
        for dim_type, limit in (
            (SearchConsoleDimensionRow.DIM_QUERY, 50),
            (SearchConsoleDimensionRow.DIM_PAGE, 50),
            (SearchConsoleDimensionRow.DIM_COUNTRY, 25),
            (SearchConsoleDimensionRow.DIM_DEVICE, 10),
        ):
            dim_res = _query([dim_type], scope=None, search_type="web", start=full_start, limit=limit)
            rows_synced += _store_dimension_rows(
                mapping,
                SearchConsoleDailyMetric.SCOPE_OVERALL,
                "web",
                dim_type,
                dim_res["rows"],
                full_start,
                end_date,
                dim_res["is_truncated"],
            )
            if dim_res["is_truncated"]:
                warnings.append(f"Organic {dim_type} rows capped at top {limit} results.")

        # 3. Google Search Generative AI Performance (AI Overviews & AI Mode)
        # Note: dimension 'query' is strictly excluded and avg_position is always None.
        try:
            genai_daily = _query(
                ["date"],
                scope=SearchConsoleDailyMetric.SCOPE_GENAI,
                search_type="web",
                start=daily_start,
                limit=250,
            )
            genai_daily_count = _store_daily_rows(
                mapping, SearchConsoleDailyMetric.SCOPE_GENAI, "web", genai_daily["rows"]
            )
            rows_synced += genai_daily_count

            genai_dim_total = 0
            for dim_type, limit in (
                (SearchConsoleDimensionRow.DIM_PAGE, 50),
                (SearchConsoleDimensionRow.DIM_COUNTRY, 25),
                (SearchConsoleDimensionRow.DIM_DEVICE, 10),
            ):
                g_res = _query(
                    [dim_type],
                    scope=SearchConsoleDailyMetric.SCOPE_GENAI,
                    search_type="web",
                    start=full_start,
                    limit=limit,
                )
                genai_dim_total += _store_dimension_rows(
                    mapping,
                    SearchConsoleDailyMetric.SCOPE_GENAI,
                    "web",
                    dim_type,
                    g_res["rows"],
                    full_start,
                    end_date,
                    g_res["is_truncated"],
                )
            rows_synced += genai_dim_total
            if genai_daily_count > 0 or genai_dim_total > 0:
                mapping.genai_available = True
                mapping.genai_note = (
                    "Covers Google Search AI Overviews and AI Mode. Queries and average position are not provided by Google for this scope."
                )
            else:
                mapping.genai_available = False
                mapping.genai_note = (
                    "No Google Search generative AI (AI Overviews / AI Mode) data was returned for this date range."
                )
        except GoogleAPIError as genai_exc:
            if genai_exc.status_code == 400:
                mapping.genai_available = False
                mapping.genai_note = (
                    "Google Search generative AI performance scope is not available for this property or date range."
                )
                warnings.append("Generative AI scope unavailable for this property (HTTP 400); organic data synced.")
            elif isinstance(genai_exc, GoogleRateLimitError):
                any_error = True
                warnings.append(f"Generative AI sync rate-limited: {genai_exc}")
            elif isinstance(genai_exc, GoogleOAuthRevokedError):
                raise
            else:
                any_error = True
                warnings.append(f"Generative AI sync partial failure: {genai_exc}")

        mapping.last_synced_at = timezone.now()
        mapping.data_start_date = full_start
        mapping.data_end_date = end_date
        mapping.last_sync_status = GoogleSyncLog.STATUS_PARTIAL if any_error else GoogleSyncLog.STATUS_SUCCESS
        mapping.last_sync_error = "; ".join(warnings)[:500] if any_error else ""
        mapping.save(
            update_fields=[
                "genai_available",
                "genai_note",
                "last_synced_at",
                "data_start_date",
                "data_end_date",
                "last_sync_status",
                "last_sync_error",
                "updated_at",
            ]
        )

        sync_log.status = mapping.last_sync_status
        sync_log.api_calls_count = api_calls
        sync_log.rows_synced = rows_synced
        sync_log.warnings = warnings
        sync_log.completed_at = timezone.now()
        sync_log.save()
        return sync_log

    except GoogleOAuthRevokedError as exc:
        err_status = GoogleSyncLog.STATUS_REVOKED
        err_msg = redact_secrets(str(exc))[:500]
    except GoogleRateLimitError as exc:
        err_status = GoogleSyncLog.STATUS_RATE_LIMITED
        err_msg = redact_secrets(str(exc))[:500]
    except GooglePermissionError as exc:
        err_status = GoogleSyncLog.STATUS_FAILED
        err_msg = redact_secrets(str(exc))[:500]
    except GoogleAPIError as exc:
        err_status = GoogleSyncLog.STATUS_PARTIAL if rows_synced > 0 else GoogleSyncLog.STATUS_FAILED
        err_msg = redact_secrets(str(exc))[:500]
    except Exception as exc:
        logger.exception("Unexpected GSC sync error for business %s", business.id)
        err_status = GoogleSyncLog.STATUS_PARTIAL if rows_synced > 0 else GoogleSyncLog.STATUS_FAILED
        err_msg = redact_secrets(str(exc))[:500]

    mapping.last_sync_status = err_status
    mapping.last_sync_error = err_msg
    mapping.save(update_fields=["last_sync_status", "last_sync_error", "updated_at"])

    sync_log.status = err_status
    sync_log.api_calls_count = api_calls
    sync_log.rows_synced = rows_synced
    sync_log.warnings = warnings
    sync_log.error_message = err_msg
    sync_log.completed_at = timezone.now()
    sync_log.save()
    return sync_log


def get_gsc_dashboard_summary(business) -> dict:
    """Read-only Search Console summary strictly separating Organic vs Generative AI performance."""
    mapping = (
        SearchConsolePropertyMapping.objects.select_related("connection")
        .filter(business=business, is_active=True)
        .first()
    )
    if mapping is None:
        return {"connected": False, "mapping": None}

    def _agg_scope(scope: str) -> dict:
        qs = SearchConsoleDailyMetric.objects.filter(
            business=business,
            mapping=mapping,
            scope=scope,
            search_type="web",
        ).order_by("metric_date")
        rows = list(qs)
        if not rows:
            return {
                "has_data": False,
                "clicks": 0,
                "impressions": 0,
                "ctr": None,
                "avg_position": None,
                "daily": [],
            }
        tot_clicks = sum(r.clicks for r in rows)
        tot_imps = sum(r.impressions for r in rows)
        ctr = round((tot_clicks / tot_imps) * 100.0, 2) if tot_imps > 0 else 0.0

        avg_pos = None
        if scope == SearchConsoleDailyMetric.SCOPE_OVERALL:
            pos_rows = [r for r in rows if r.avg_position is not None and r.impressions > 0]
            if pos_rows:
                w_sum = sum(r.avg_position * r.impressions for r in pos_rows)
                i_sum = sum(r.impressions for r in pos_rows)
                avg_pos = round(w_sum / i_sum, 2) if i_sum > 0 else None

        return {
            "has_data": True,
            "clicks": tot_clicks,
            "impressions": tot_imps,
            "ctr": ctr,
            "avg_position": avg_pos,
            "daily": [
                {
                    "date": r.metric_date.isoformat(),
                    "label": r.metric_date.strftime("%d %b"),
                    "clicks": r.clicks,
                    "impressions": r.impressions,
                    "ctr": r.ctr,
                    "avg_position": r.avg_position,
                }
                for r in rows
            ],
        }

    def _dims(scope: str, dim_type: str, limit: int = 20) -> list[dict]:
        return list(
            SearchConsoleDimensionRow.objects.filter(
                business=business,
                mapping=mapping,
                scope=scope,
                search_type="web",
                dimension_type=dim_type,
            )
            .order_by("-impressions", "-clicks")[:limit]
            .values("dimension_value", "clicks", "impressions", "ctr", "avg_position", "is_truncated")
        )

    organic = _agg_scope(SearchConsoleDailyMetric.SCOPE_OVERALL)
    genai = _agg_scope(SearchConsoleDailyMetric.SCOPE_GENAI)

    top_pages = _dims(SearchConsoleDailyMetric.SCOPE_OVERALL, SearchConsoleDimensionRow.DIM_PAGE, 25)
    high_imp_low_ctr = [
        p for p in top_pages if p["impressions"] >= 50 and p["ctr"] < 3.0
    ][:10]

    return {
        "connected": True,
        "mapping": mapping,
        "connection_status": mapping.connection.status,
        "site_url": mapping.site_url,
        "data_start_date": mapping.data_start_date,
        "data_end_date": mapping.data_end_date,
        "last_synced_at": mapping.last_synced_at,
        "last_sync_status": mapping.last_sync_status,
        "last_sync_error": mapping.last_sync_error,
        "organic": organic,
        "generative_ai": genai,
        "genai_available": mapping.genai_available,
        "genai_note": mapping.genai_note,
        "top_queries": _dims(SearchConsoleDailyMetric.SCOPE_OVERALL, SearchConsoleDimensionRow.DIM_QUERY, 25),
        "top_pages": top_pages,
        "high_imp_low_ctr_pages": high_imp_low_ctr,
        "organic_countries": _dims(SearchConsoleDailyMetric.SCOPE_OVERALL, SearchConsoleDimensionRow.DIM_COUNTRY, 15),
        "organic_devices": _dims(SearchConsoleDailyMetric.SCOPE_OVERALL, SearchConsoleDimensionRow.DIM_DEVICE, 10),
        "genai_pages": _dims(SearchConsoleDailyMetric.SCOPE_GENAI, SearchConsoleDimensionRow.DIM_PAGE, 25),
        "genai_countries": _dims(SearchConsoleDailyMetric.SCOPE_GENAI, SearchConsoleDimensionRow.DIM_COUNTRY, 15),
        "genai_devices": _dims(SearchConsoleDailyMetric.SCOPE_GENAI, SearchConsoleDimensionRow.DIM_DEVICE, 10),
    }
