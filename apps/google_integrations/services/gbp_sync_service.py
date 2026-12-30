"""Google Business Profile read-only location mapping, sync & dashboard summaries.

Strict rules:
- Strictly READ-ONLY: never edits business listings, posts, reviews, or hours.
- Never consumes AI Answer Credits.
- Uses `locations.fetchMultiDailyMetricsTimeSeries` and `searchkeywords.impressions.monthly.list`.
- Distinguishes NULL (metric not returned by API) from 0 (explicit zero activity).
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Optional

from django.db import transaction
from django.utils import timezone

from apps.google_integrations.models import (
    BusinessProfileDailyMetric,
    BusinessProfileKeywordMetric,
    BusinessProfileLocationMapping,
    GoogleOAuthConnection,
    GoogleSyncLog,
)
from apps.google_integrations.services.oauth_service import (
    get_integration_config,
    get_valid_access_token,
    log_google_audit,
)
from config.logging_utils import redact_secrets
from integrations.google_business_profile import (
    SUPPORTED_DAILY_METRICS,
    extract_location_profile_fields,
    fetch_multi_daily_metrics,
    get_location_details,
    list_accounts,
    list_locations,
    list_monthly_search_keywords,
)
from integrations.google_oauth import (
    GoogleAPIError,
    GoogleOAuthRevokedError,
    GooglePermissionError,
    GoogleRateLimitError,
)

logger = logging.getLogger(__name__)


def _call_with_refresh(connection: GoogleOAuthConnection, fn):
    token = get_valid_access_token(connection)
    try:
        return fn(token)
    except GoogleOAuthRevokedError:
        new_token = get_valid_access_token(connection, force_refresh=True)
        return fn(new_token)


def compute_profile_completeness(fields: dict) -> tuple[float, dict]:
    """Deterministic completeness checklist across 8 core read-only GBP profile fields."""
    checks = [
        ("title", "Business Name", bool((fields.get("location_title") or "").strip()), 15),
        ("primary_category", "Primary Category", bool((fields.get("primary_category") or "").strip()), 15),
        ("storefront_address", "Address / Location", bool(fields.get("storefront_address")), 15),
        ("phone_number", "Phone Number", bool((fields.get("phone_number") or "").strip()), 10),
        ("website_uri", "Website URL", bool((fields.get("website_uri") or "").strip()), 15),
        ("regular_hours", "Business Hours", bool((fields.get("regular_hours") or {}).get("periods")), 10),
        ("profile_description", "Business Description", bool((fields.get("profile_description") or "").strip()), 10),
        ("service_items", "Services Listed", bool(fields.get("service_items")), 10),
    ]
    earned = 0
    items = []
    missing = []
    for key, label, ok, weight in checks:
        if ok:
            earned += weight
        else:
            missing.append(label)
        items.append({"key": key, "label": label, "complete": ok, "weight": weight})
    return float(earned), {"items": items, "missing_labels": missing}


def _require_gbp_ready() -> None:
    cfg = get_integration_config()
    if not cfg.is_gbp_ready():
        issues = cfg.gbp_readiness_issues()
        raise ValueError(
            issues[0] if issues else "Google Business Profile API access is currently disabled or pending approval."
        )


def list_customer_gbp_locations(connection: GoogleOAuthConnection) -> list[dict]:
    """Fetch all GBP accounts and locations accessible to the customer's OAuth connection."""
    _require_gbp_ready()
    accounts = _call_with_refresh(connection, lambda tok: list_accounts(tok))
    grouped: list[dict] = []
    for acct in accounts:
        acct_name = str(acct.get("name") or "").strip()
        acct_title = str(acct.get("accountName") or acct_name).strip()
        locs = _call_with_refresh(connection, lambda tok, a=acct_name: list_locations(tok, a))
        parsed_locs = [extract_location_profile_fields(loc) for loc in locs]
        grouped.append(
            {
                "account_name": acct_name,
                "account_display_name": acct_title,
                "account_type": str(acct.get("type") or ""),
                "locations": parsed_locs,
            }
        )
    return grouped


def connect_business_gbp_location(
    *,
    customer,
    business,
    connection: GoogleOAuthConnection,
    account_name: str,
    location_name: str,
    ip_address: Optional[str] = None,
) -> BusinessProfileLocationMapping:
    """Verify ownership & customer authorization, then map one GBP location (read-only) to a business."""
    _require_gbp_ready()
    if business.owner_id != customer.id:
        raise PermissionError("You do not own this business.")
    if connection.customer_id != customer.id or connection.service_type != GoogleOAuthConnection.SERVICE_GBP:
        raise PermissionError("Invalid Google Business Profile connection for this account.")

    clean_acct = (account_name or "").strip().strip("/")
    clean_loc = (location_name or "").strip().strip("/")
    if not clean_acct.startswith("accounts/") or not clean_loc.startswith("locations/"):
        raise ValueError("Invalid Google Business Profile account or location identifier.")

    grouped = list_customer_gbp_locations(connection)
    found_acct = None
    found_loc = None
    for grp in grouped:
        if grp["account_name"] == clean_acct:
            found_acct = grp
            for loc in grp["locations"]:
                if loc["location_name"] == clean_loc:
                    found_loc = loc
                    break
            break

    if found_acct is None or found_loc is None:
        raise ValueError("The selected Business Profile location is not authorized under your Google account.")

    score, comp_details = compute_profile_completeness(found_loc)
    mapping, _ = BusinessProfileLocationMapping.objects.update_or_create(
        business=business,
        defaults={
            "connection": connection,
            "account_name": clean_acct,
            "account_display_name": found_acct["account_display_name"],
            "location_name": clean_loc,
            "location_title": found_loc["location_title"],
            "primary_category": found_loc["primary_category"],
            "additional_categories": found_loc["additional_categories"],
            "storefront_address": found_loc["storefront_address"],
            "phone_number": found_loc["phone_number"],
            "website_uri": found_loc["website_uri"],
            "regular_hours": found_loc["regular_hours"],
            "service_items": found_loc["service_items"],
            "profile_description": found_loc["profile_description"],
            "profile_metadata": found_loc["profile_metadata"],
            "completeness_score": score,
            "completeness_details": comp_details,
            "is_active": True,
            "last_sync_error": "",
        },
    )
    log_google_audit(
        service_type=GoogleOAuthConnection.SERVICE_GBP,
        event_type="location_mapped",
        customer=customer,
        business=business,
        message=f"Mapped GBP location '{found_loc['location_title'] or clean_loc}' to '{business.name}'.",
        metadata={"account_name": clean_acct, "location_name": clean_loc},
        ip_address=ip_address,
    )
    return mapping


def _recent_months(count: int = 2) -> list[tuple[int, int]]:
    today = timezone.localdate()
    y, m = today.year, today.month
    months: list[tuple[int, int]] = []
    for _ in range(max(1, count)):
        months.append((y, m))
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    months.reverse()
    return months


def sync_business_gbp(
    business,
    *,
    days: Optional[int] = None,
    force_full: bool = False,
) -> GoogleSyncLog:
    """Read-only incremental sync of GBP profile info, daily metrics & monthly search keywords.

    Strictly does NOT consume AI Answer Credits and NEVER modifies Google Business Profile data.
    """
    _require_gbp_ready()
    mapping = BusinessProfileLocationMapping.objects.select_related("connection").filter(
        business=business, is_active=True
    ).first()
    if mapping is None:
        raise ValueError("No active Google Business Profile location is mapped to this business.")
    if mapping.connection.status != GoogleOAuthConnection.STATUS_CONNECTED:
        raise ValueError(
            f"Google Business Profile connection is {mapping.connection.get_status_display()}. Please reconnect."
        )

    cfg = get_integration_config()
    lookback = max(1, min(int(days or cfg.gbp_default_lookback_days or 28), 180))
    end_date = timezone.localdate() - timedelta(days=2)
    full_start = end_date - timedelta(days=lookback - 1)

    sync_log = GoogleSyncLog.objects.create(
        customer=business.owner,
        business=business,
        service_type=GoogleOAuthConnection.SERVICE_GBP,
        status=GoogleSyncLog.STATUS_SUCCESS,
        date_start=full_start,
        date_end=end_date,
    )

    api_calls = 0
    rows_synced = 0
    warnings: list[str] = []
    any_error = False
    conn = mapping.connection

    try:
        # 1. Refresh location profile details (read-only)
        api_calls += 1
        details = _call_with_refresh(conn, lambda tok: get_location_details(tok, mapping.location_name))
        fields = extract_location_profile_fields(details)
        score, comp_details = compute_profile_completeness(fields)
        for attr, val in fields.items():
            if attr != "location_name":
                setattr(mapping, attr, val)
        mapping.completeness_score = score
        mapping.completeness_details = comp_details

        # 2. Fetch daily performance metrics via `locations.fetchMultiDailyMetricsTimeSeries`
        daily_start = full_start
        if not force_full:
            latest_dt = (
                BusinessProfileDailyMetric.objects.filter(mapping=mapping)
                .order_by("-metric_date")
                .values_list("metric_date", flat=True)
                .first()
            )
            if latest_dt:
                # Refresh recent 3-day window for late-arriving data.
                daily_start = max(full_start, latest_dt - timedelta(days=2))

        api_calls += 1
        metric_rows = _call_with_refresh(
            conn,
            lambda tok: fetch_multi_daily_metrics(
                tok,
                mapping.location_name,
                start_date=daily_start,
                end_date=end_date,
                daily_metrics=SUPPORTED_DAILY_METRICS,
            ),
        )
        for r in metric_rows:
            BusinessProfileDailyMetric.objects.update_or_create(
                business=business,
                mapping=mapping,
                metric_date=r["date"],
                metric_type=r["metric_type"],
                defaults={"value": r["value"]},  # preserves None vs 0!
            )
            rows_synced += 1

        # 3. Monthly search keyword impressions (last 2 months)
        for yr, mo in _recent_months(2):
            try:
                api_calls += 1
                kw_rows = _call_with_refresh(
                    conn,
                    lambda tok, y=yr, m=mo: list_monthly_search_keywords(
                        tok,
                        mapping.location_name,
                        start_year=y,
                        start_month=m,
                        end_year=y,
                        end_month=m,
                    ),
                )
                with transaction.atomic():
                    BusinessProfileKeywordMetric.objects.filter(
                        business=business,
                        mapping=mapping,
                        year=yr,
                        month=mo,
                    ).delete()
                    objs = [
                        BusinessProfileKeywordMetric(
                            business=business,
                            mapping=mapping,
                            year=yr,
                            month=mo,
                            keyword=kr["keyword"][:500],
                            impressions_value=kr["impressions_value"],
                            impressions_threshold=kr["impressions_threshold"],
                        )
                        for kr in kw_rows
                    ]
                    if objs:
                        BusinessProfileKeywordMetric.objects.bulk_create(objs)
                    rows_synced += len(objs)
            except GoogleOAuthRevokedError:
                raise
            except GoogleAPIError as kw_exc:
                any_error = True
                warnings.append(f"Search keywords sync failed for {yr}-{mo:02d}: {kw_exc}")

        mapping.last_synced_at = timezone.now()
        mapping.data_start_date = full_start
        mapping.data_end_date = end_date
        mapping.last_sync_status = GoogleSyncLog.STATUS_PARTIAL if any_error else GoogleSyncLog.STATUS_SUCCESS
        mapping.last_sync_error = "; ".join(warnings)[:500] if any_error else ""
        mapping.save()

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
        logger.exception("Unexpected GBP sync error for business %s", business.id)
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


def _sum_metric(rows_by_type: dict[str, list[Optional[int]]], metric_types: tuple[str, ...]) -> Optional[int]:
    """Sum metric values distinguishing missing data (None) from explicit zero activity (0)."""
    seen_any = False
    total = 0
    for mt in metric_types:
        vals = rows_by_type.get(mt) or []
        for v in vals:
            if v is not None:
                seen_any = True
                total += v
    return total if seen_any else None


def get_gbp_dashboard_summary(business) -> dict:
    """Read-only Local Business Performance summary from stored GBP database records."""
    mapping = (
        BusinessProfileLocationMapping.objects.select_related("connection")
        .filter(business=business, is_active=True)
        .first()
    )
    if mapping is None:
        return {"connected": False, "mapping": None}

    daily_rows = list(
        BusinessProfileDailyMetric.objects.filter(business=business, mapping=mapping).order_by("metric_date")
    )
    by_type: dict[str, list[Optional[int]]] = {}
    by_date: dict[date, dict[str, Optional[int]]] = {}
    for r in daily_rows:
        by_type.setdefault(r.metric_type, []).append(r.value)
        by_date.setdefault(r.metric_date, {})[r.metric_type] = r.value

    imp_types = (
        BusinessProfileDailyMetric.METRIC_DESKTOP_MAPS,
        BusinessProfileDailyMetric.METRIC_DESKTOP_SEARCH,
        BusinessProfileDailyMetric.METRIC_MOBILE_MAPS,
        BusinessProfileDailyMetric.METRIC_MOBILE_SEARCH,
    )
    search_imp_types = (
        BusinessProfileDailyMetric.METRIC_DESKTOP_SEARCH,
        BusinessProfileDailyMetric.METRIC_MOBILE_SEARCH,
    )
    maps_imp_types = (
        BusinessProfileDailyMetric.METRIC_DESKTOP_MAPS,
        BusinessProfileDailyMetric.METRIC_MOBILE_MAPS,
    )

    daily_series = []
    for d in sorted(by_date.keys()):
        dm = by_date[d]
        imp_vals = [dm.get(t) for t in imp_types if dm.get(t) is not None]
        daily_series.append(
            {
                "date": d.isoformat(),
                "label": d.strftime("%d %b"),
                "impressions": sum(imp_vals) if imp_vals else None,
                "website_clicks": dm.get(BusinessProfileDailyMetric.METRIC_WEBSITE_CLICKS),
                "call_clicks": dm.get(BusinessProfileDailyMetric.METRIC_CALL_CLICKS),
                "direction_requests": dm.get(BusinessProfileDailyMetric.METRIC_DIRECTION_REQUESTS),
            }
        )

    latest_kw_month = (
        BusinessProfileKeywordMetric.objects.filter(business=business, mapping=mapping)
        .order_by("-year", "-month")
        .values_list("year", "month")
        .first()
    )
    keywords = []
    if latest_kw_month:
        ky, km = latest_kw_month
        keywords = list(
            BusinessProfileKeywordMetric.objects.filter(
                business=business, mapping=mapping, year=ky, month=km
            ).order_by("-impressions_value", "keyword")[:30]
        )

    return {
        "connected": True,
        "mapping": mapping,
        "connection_status": mapping.connection.status,
        "location_title": mapping.location_title,
        "primary_category": mapping.primary_category,
        "additional_categories": mapping.additional_categories,
        "formatted_address": mapping.formatted_address(),
        "phone_number": mapping.phone_number,
        "website_uri": mapping.website_uri,
        "completeness_score": mapping.completeness_score,
        "completeness_details": mapping.completeness_details or {"items": [], "missing_labels": []},
        "data_start_date": mapping.data_start_date,
        "data_end_date": mapping.data_end_date,
        "last_synced_at": mapping.last_synced_at,
        "last_sync_status": mapping.last_sync_status,
        "last_sync_error": mapping.last_sync_error,
        "total_impressions": _sum_metric(by_type, imp_types),
        "search_impressions": _sum_metric(by_type, search_imp_types),
        "maps_impressions": _sum_metric(by_type, maps_imp_types),
        "desktop_search_impressions": _sum_metric(by_type, (BusinessProfileDailyMetric.METRIC_DESKTOP_SEARCH,)),
        "mobile_search_impressions": _sum_metric(by_type, (BusinessProfileDailyMetric.METRIC_MOBILE_SEARCH,)),
        "desktop_maps_impressions": _sum_metric(by_type, (BusinessProfileDailyMetric.METRIC_DESKTOP_MAPS,)),
        "mobile_maps_impressions": _sum_metric(by_type, (BusinessProfileDailyMetric.METRIC_MOBILE_MAPS,)),
        "website_clicks": _sum_metric(by_type, (BusinessProfileDailyMetric.METRIC_WEBSITE_CLICKS,)),
        "call_clicks": _sum_metric(by_type, (BusinessProfileDailyMetric.METRIC_CALL_CLICKS,)),
        "direction_requests": _sum_metric(by_type, (BusinessProfileDailyMetric.METRIC_DIRECTION_REQUESTS,)),
        "daily_series": daily_series,
        "keywords": keywords,
        "keywords_period": f"{latest_kw_month[0]}-{latest_kw_month[1]:02d}" if latest_kw_month else "",
    }
