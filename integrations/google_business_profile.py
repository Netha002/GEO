"""Official Google Business Profile APIs client (STRICTLY READ-ONLY).

Uses current supported endpoints only:
- Account Management API v1: `GET /v1/accounts`
- Business Information API v1: `GET /v1/{account}/locations`, `GET /v1/{location}`
- Business Profile Performance API v1:
  - `GET /v1/{location}:fetchMultiDailyMetricsTimeSeries`
  - `GET /v1/{location}/searchkeywords/impressions/monthly`

Strictly excluded:
- No mutation methods (POST/PATCH/PUT/DELETE) — never edits listings, posts, reviews, or hours.
- No deprecated `BUSINESS_CONVERSATIONS` metric.
- No discontinued legacy Q&A endpoints.
"""
from __future__ import annotations

from datetime import date
from typing import Any

import requests

from integrations.google_oauth import (
    GoogleServiceUnavailableError,
    raise_for_google_response,
)

GBP_ACCOUNTS_URL = "https://mybusinessaccountmanagement.googleapis.com/v1/accounts"
GBP_INFO_BASE = "https://mybusinessbusinessinformation.googleapis.com/v1"
GBP_PERF_BASE = "https://businessprofileperformance.googleapis.com/v1"

LOCATION_READ_MASK = (
    "name,title,categories,storefrontAddress,phoneNumbers,"
    "websiteUri,regularHours,profile,serviceItems,metadata"
)

SUPPORTED_DAILY_METRICS = (
    "BUSINESS_IMPRESSIONS_DESKTOP_MAPS",
    "BUSINESS_IMPRESSIONS_DESKTOP_SEARCH",
    "BUSINESS_IMPRESSIONS_MOBILE_MAPS",
    "BUSINESS_IMPRESSIONS_MOBILE_SEARCH",
    "WEBSITE_CLICKS",
    "CALL_CLICKS",
    "BUSINESS_DIRECTION_REQUESTS",
)


def _auth_headers(access_token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
    }


def list_accounts(access_token: str, *, page_size: int = 20, timeout: int = 20) -> list[dict[str, Any]]:
    """List Google Business Profile accounts accessible to the authenticated user (read-only GET)."""
    accounts: list[dict[str, Any]] = []
    page_token = ""
    for _ in range(10):
        params: dict[str, Any] = {"pageSize": max(1, min(page_size, 20))}
        if page_token:
            params["pageToken"] = page_token
        try:
            resp = requests.get(GBP_ACCOUNTS_URL, headers=_auth_headers(access_token), params=params, timeout=timeout)
        except requests.RequestException as exc:
            raise GoogleServiceUnavailableError(f"Could not reach GBP Account Management API: {exc}") from exc
        raise_for_google_response(resp, context="GBP list_accounts")
        payload = resp.json() or {}
        for item in payload.get("accounts") or []:
            if isinstance(item, dict) and item.get("name"):
                accounts.append(item)
        page_token = str(payload.get("nextPageToken") or "").strip()
        if not page_token:
            break
    return accounts


def list_locations(
    access_token: str,
    account_name: str,
    *,
    page_size: int = 100,
    timeout: int = 25,
) -> list[dict[str, Any]]:
    """List authorized locations under a GBP account (read-only GET with required readMask)."""
    clean_account = account_name.strip().strip("/")
    if not clean_account.startswith("accounts/"):
        raise ValueError("Invalid GBP account_name format; expected 'accounts/{accountId}'.")

    url = f"{GBP_INFO_BASE}/{clean_account}/locations"
    locations: list[dict[str, Any]] = []
    page_token = ""
    for _ in range(10):
        params: dict[str, Any] = {
            "readMask": LOCATION_READ_MASK,
            "pageSize": max(1, min(page_size, 100)),
        }
        if page_token:
            params["pageToken"] = page_token
        try:
            resp = requests.get(url, headers=_auth_headers(access_token), params=params, timeout=timeout)
        except requests.RequestException as exc:
            raise GoogleServiceUnavailableError(f"Could not reach GBP Business Information API: {exc}") from exc
        raise_for_google_response(resp, context="GBP list_locations")
        payload = resp.json() or {}
        for item in payload.get("locations") or []:
            if isinstance(item, dict) and item.get("name"):
                locations.append(item)
        page_token = str(payload.get("nextPageToken") or "").strip()
        if not page_token:
            break
    return locations


def get_location_details(access_token: str, location_name: str, *, timeout: int = 20) -> dict[str, Any]:
    """Fetch read-only location profile information from Business Information API v1."""
    clean_loc = location_name.strip().strip("/")
    if not clean_loc.startswith("locations/"):
        raise ValueError("Invalid GBP location_name format; expected 'locations/{locationId}'.")

    url = f"{GBP_INFO_BASE}/{clean_loc}"
    try:
        resp = requests.get(
            url,
            headers=_auth_headers(access_token),
            params={"readMask": LOCATION_READ_MASK},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise GoogleServiceUnavailableError(f"Could not reach GBP Business Information API: {exc}") from exc
    raise_for_google_response(resp, context="GBP get_location_details")
    return resp.json() or {}


def fetch_multi_daily_metrics(
    access_token: str,
    location_name: str,
    *,
    start_date: date,
    end_date: date,
    daily_metrics: tuple[str, ...] | list[str] = SUPPORTED_DAILY_METRICS,
    timeout: int = 25,
) -> list[dict[str, Any]]:
    """Call `locations.fetchMultiDailyMetricsTimeSeries` (read-only GET).

    Returns a list of dicts: `{"metric_type": str, "date": date, "value": int | None}`.
    Explicitly preserves `None` (missing/unreturned) separately from `0` (zero activity).
    """
    clean_loc = location_name.strip().strip("/")
    if not clean_loc.startswith("locations/"):
        raise ValueError("Invalid GBP location_name format; expected 'locations/{locationId}'.")

    requested_metrics = [m for m in daily_metrics if m and m != "BUSINESS_CONVERSATIONS"]
    if not requested_metrics:
        return []

    params: list[tuple[str, str]] = [("dailyMetrics", m) for m in requested_metrics]
    params.extend(
        [
            ("dailyRange.start_date.year", str(start_date.year)),
            ("dailyRange.start_date.month", str(start_date.month)),
            ("dailyRange.start_date.day", str(start_date.day)),
            ("dailyRange.end_date.year", str(end_date.year)),
            ("dailyRange.end_date.month", str(end_date.month)),
            ("dailyRange.end_date.day", str(end_date.day)),
        ]
    )

    url = f"{GBP_PERF_BASE}/{clean_loc}:fetchMultiDailyMetricsTimeSeries"
    try:
        resp = requests.get(url, headers=_auth_headers(access_token), params=params, timeout=timeout)
    except requests.RequestException as exc:
        raise GoogleServiceUnavailableError(f"Could not reach GBP Performance API: {exc}") from exc
    raise_for_google_response(resp, context="GBP fetchMultiDailyMetricsTimeSeries")
    payload = resp.json() or {}

    rows: list[dict[str, Any]] = []
    for multi in payload.get("multiDailyMetricTimeSeries") or []:
        if not isinstance(multi, dict):
            continue
        for series in multi.get("dailyMetricTimeSeries") or []:
            if not isinstance(series, dict):
                continue
            metric_type = str(series.get("dailyMetric") or "").strip()
            if not metric_type or metric_type == "BUSINESS_CONVERSATIONS":
                continue
            ts = series.get("timeSeries") or {}
            for dv in ts.get("datedValues") or []:
                if not isinstance(dv, dict):
                    continue
                d_obj = dv.get("date") or {}
                try:
                    metric_dt = date(
                        int(d_obj["year"]),
                        int(d_obj["month"]),
                        int(d_obj["day"]),
                    )
                except (KeyError, TypeError, ValueError):
                    continue
                raw_val = dv.get("value")
                if raw_val is None or raw_val == "":
                    parsed_val: int | None = None
                else:
                    try:
                        parsed_val = int(raw_val)
                    except (TypeError, ValueError):
                        parsed_val = None
                rows.append(
                    {
                        "metric_type": metric_type,
                        "date": metric_dt,
                        "value": parsed_val,
                    }
                )
    return rows


def list_monthly_search_keywords(
    access_token: str,
    location_name: str,
    *,
    start_year: int,
    start_month: int,
    end_year: int,
    end_month: int,
    page_size: int = 100,
    timeout: int = 25,
) -> list[dict[str, Any]]:
    """Call `locations.searchkeywords.impressions.monthly.list` (read-only GET)."""
    clean_loc = location_name.strip().strip("/")
    if not clean_loc.startswith("locations/"):
        raise ValueError("Invalid GBP location_name format; expected 'locations/{locationId}'.")

    url = f"{GBP_PERF_BASE}/{clean_loc}/searchkeywords/impressions/monthly"
    results: list[dict[str, Any]] = []
    page_token = ""
    for _ in range(5):
        params: dict[str, Any] = {
            "monthlyRange.start_month.year": int(start_year),
            "monthlyRange.start_month.month": int(start_month),
            "monthlyRange.end_month.year": int(end_year),
            "monthlyRange.end_month.month": int(end_month),
            "pageSize": max(1, min(page_size, 100)),
        }
        if page_token:
            params["pageToken"] = page_token
        try:
            resp = requests.get(url, headers=_auth_headers(access_token), params=params, timeout=timeout)
        except requests.RequestException as exc:
            raise GoogleServiceUnavailableError(f"Could not reach GBP search keywords API: {exc}") from exc
        raise_for_google_response(resp, context="GBP list_monthly_search_keywords")
        payload = resp.json() or {}
        for item in payload.get("searchKeywordsCounts") or []:
            if not isinstance(item, dict):
                continue
            kw = str(item.get("searchKeyword") or "").strip()
            if not kw:
                continue
            iv = item.get("insightsValue") or {}
            raw_v = iv.get("value")
            raw_t = iv.get("threshold")
            val_int: int | None = None
            thr_int: int | None = None
            if raw_v is not None and raw_v != "":
                try:
                    val_int = int(raw_v)
                except (TypeError, ValueError):
                    val_int = None
            if raw_t is not None and raw_t != "":
                try:
                    thr_int = int(raw_t)
                except (TypeError, ValueError):
                    thr_int = None
            results.append(
                {
                    "keyword": kw,
                    "impressions_value": val_int,
                    "impressions_threshold": thr_int,
                }
            )
        page_token = str(payload.get("nextPageToken") or "").strip()
        if not page_token:
            break
    return results


def extract_location_profile_fields(loc_payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize read-only fields from a Business Information API Location resource."""
    cats = loc_payload.get("categories") or {}
    primary_cat = ""
    if isinstance(cats.get("primaryCategory"), dict):
        primary_cat = str(cats["primaryCategory"].get("displayName") or cats["primaryCategory"].get("name") or "")
    additional_cats: list[str] = []
    for c in cats.get("additionalCategories") or []:
        if isinstance(c, dict):
            name = str(c.get("displayName") or c.get("name") or "").strip()
            if name:
                additional_cats.append(name)

    phones = loc_payload.get("phoneNumbers") or {}
    primary_phone = str(phones.get("primaryPhone") or "").strip()

    profile = loc_payload.get("profile") or {}
    description = str(profile.get("description") or "").strip()

    return {
        "location_name": str(loc_payload.get("name") or "").strip(),
        "location_title": str(loc_payload.get("title") or "").strip(),
        "primary_category": primary_cat,
        "additional_categories": additional_cats,
        "storefront_address": loc_payload.get("storefrontAddress") if isinstance(loc_payload.get("storefrontAddress"), dict) else {},
        "phone_number": primary_phone,
        "website_uri": str(loc_payload.get("websiteUri") or "").strip(),
        "regular_hours": loc_payload.get("regularHours") if isinstance(loc_payload.get("regularHours"), dict) else {},
        "service_items": loc_payload.get("serviceItems") if isinstance(loc_payload.get("serviceItems"), list) else [],
        "profile_description": description,
        "profile_metadata": loc_payload.get("metadata") if isinstance(loc_payload.get("metadata"), dict) else {},
    }
