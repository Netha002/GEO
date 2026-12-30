"""Official Google Search Console API v3 client (read-only).

Supports:
- Listing authorized Search Console properties (`GET /sites`)
- Organic Search Analytics (`POST /sites/{siteUrl}/searchAnalytics/query`)
- Generative AI Search Performance (`scope="generativeAi"`, covering Google Search AI Overviews
  and AI Mode, plus generative AI features in Discover).

Important API rules verified against official documentation:
https://developers.google.com/webmaster-tools/v1/searchanalytics/query
- For `scope="generativeAi"`:
  - Supported `type` values: `web`, `webMultimodal`, `discover`.
  - Supported `dimensions`: `date`, `page`, `country`, `device` (`query` is NOT supported).
  - Average `position` is NOT returned for generative AI metrics and is always forced to None.
"""
from __future__ import annotations

from datetime import date
from typing import Any
from urllib.parse import quote, urlparse

import requests

from integrations.google_oauth import (
    GoogleServiceUnavailableError,
    raise_for_google_response,
)

GSC_BASE_URL = "https://searchconsole.googleapis.com/webmasters/v3"
SUPPORTED_ORGANIC_SEARCH_TYPES = ("web", "image", "video", "news", "discover", "googleNews")
SUPPORTED_GENAI_SEARCH_TYPES = ("web", "webMultimodal", "discover")
SUPPORTED_GENAI_DIMENSIONS = ("date", "page", "country", "device")


def _auth_headers(access_token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
    }


def list_sites(access_token: str, *, timeout: int = 20) -> list[dict[str, str]]:
    """Return authorized Search Console properties for the authenticated Google account."""
    url = f"{GSC_BASE_URL}/sites"
    try:
        resp = requests.get(url, headers=_auth_headers(access_token), timeout=timeout)
    except requests.RequestException as exc:
        raise GoogleServiceUnavailableError(f"Could not reach Google Search Console API: {exc}") from exc
    raise_for_google_response(resp, context="Search Console list_sites")
    payload = resp.json() or {}
    entries = payload.get("siteEntry") or []
    result: list[dict[str, str]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        site_url = str(item.get("siteUrl") or "").strip()
        if not site_url:
            continue
        result.append(
            {
                "site_url": site_url,
                "permission_level": str(item.get("permissionLevel") or "").strip(),
            }
        )
    return result


def query_search_analytics(
    access_token: str,
    *,
    site_url: str,
    start_date: date,
    end_date: date,
    dimensions: list[str] | tuple[str, ...],
    search_type: str = "web",
    scope: str | None = None,
    row_limit: int = 100,
    start_row: int = 0,
    timeout: int = 25,
) -> dict[str, Any]:
    """Query Google Search Analytics API with strict validation for `scope='generativeAi'`."""
    dims = [str(d).strip() for d in (dimensions or []) if str(d).strip()]
    eff_scope = (scope or "").strip() or None
    eff_type = (search_type or "web").strip()

    if eff_scope == "generativeAi":
        if "query" in dims:
            raise ValueError("Dimension 'query' is not supported for Search Console scope='generativeAi'.")
        for d in dims:
            if d not in SUPPORTED_GENAI_DIMENSIONS:
                raise ValueError(f"Dimension '{d}' is not supported for scope='generativeAi'.")
        if eff_type not in SUPPORTED_GENAI_SEARCH_TYPES:
            raise ValueError(f"Search type '{eff_type}' is not supported for scope='generativeAi'.")

    bounded_limit = max(1, min(int(row_limit or 100), 25000))
    body: dict[str, Any] = {
        "startDate": start_date.isoformat(),
        "endDate": end_date.isoformat(),
        "dimensions": dims,
        "type": eff_type,
        "rowLimit": bounded_limit,
        "startRow": max(0, int(start_row or 0)),
    }
    if eff_scope:
        body["scope"] = eff_scope

    encoded_site = quote(site_url, safe="")
    url = f"{GSC_BASE_URL}/sites/{encoded_site}/searchAnalytics/query"
    try:
        resp = requests.post(
            url,
            headers={**_auth_headers(access_token), "Content-Type": "application/json"},
            json=body,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise GoogleServiceUnavailableError(f"Could not reach Search Analytics API: {exc}") from exc

    raise_for_google_response(resp, context=f"Search Analytics query (scope={eff_scope or 'overall'})")
    payload = resp.json() or {}
    raw_rows = payload.get("rows") or []

    parsed_rows: list[dict[str, Any]] = []
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        keys = [str(k) for k in (row.get("keys") or [])]
        clicks = int(round(float(row.get("clicks") or 0)))
        impressions = int(round(float(row.get("impressions") or 0)))
        ctr_raw = row.get("ctr")
        if ctr_raw is not None:
            ctr_pct = round(float(ctr_raw) * 100.0, 2)
        elif impressions > 0:
            ctr_pct = round((clicks / impressions) * 100.0, 2)
        else:
            ctr_pct = 0.0

        # Never invent average position for generative AI reporting.
        if eff_scope == "generativeAi":
            pos_val: float | None = None
        else:
            raw_pos = row.get("position")
            pos_val = round(float(raw_pos), 2) if raw_pos is not None else None

        parsed_rows.append(
            {
                "keys": keys,
                "clicks": max(0, clicks),
                "impressions": max(0, impressions),
                "ctr": max(0.0, min(100.0, ctr_pct)),
                "position": pos_val,
            }
        )

    return {
        "rows": parsed_rows,
        "response_aggregation_type": str(payload.get("responseAggregationType") or ""),
        "is_truncated": len(raw_rows) >= bounded_limit,
        "row_limit": bounded_limit,
        "scope": eff_scope or "overall",
        "search_type": eff_type,
        "dimensions": dims,
    }


def _extract_property_domain(site_url: str) -> str:
    raw = (site_url or "").strip().lower()
    if raw.startswith("sc-domain:"):
        host = raw[len("sc-domain:"):].strip().strip("/")
    else:
        parsed = urlparse(raw if "://" in raw else f"https://{raw}")
        host = (parsed.hostname or "").strip().lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def validate_property_against_business(
    site_url: str,
    business_normalized_domain: str,
) -> tuple[bool, str, str]:
    """Check whether a Search Console property matches a business's normalized domain.

    Returns `(is_match, match_status, explanation)`.
    """
    prop_domain = _extract_property_domain(site_url)
    biz_domain = (business_normalized_domain or "").strip().lower()
    if biz_domain.startswith("www."):
        biz_domain = biz_domain[4:]

    if not prop_domain or not biz_domain:
        return False, "mismatch", "Could not compare property domain with business website."
    if prop_domain == biz_domain:
        return True, "exact_match", f"Matches business website domain ({biz_domain})."
    if prop_domain.endswith(f".{biz_domain}") or biz_domain.endswith(f".{prop_domain}"):
        return True, "subdomain_match", f"Subdomain match between {prop_domain} and {biz_domain}."
    return (
        False,
        "mismatch",
        f"Property domain '{prop_domain}' does not match business domain '{biz_domain}'.",
    )
