"""Multi-source, strictly tenant-scoped evidence context builder for the GEO Growth Center.

Reads strictly from stored database records (zero external API calls).
Keeps Gemini AI Monitoring, Search Console Organic, Search Console Generative AI,
and Google Business Profile strictly separated.
"""
from __future__ import annotations

from apps.google_integrations.services.gbp_sync_service import get_gbp_dashboard_summary
from apps.google_integrations.services.gsc_sync_service import get_gsc_dashboard_summary
from apps.growth.models import GrowthTarget, GrowthTask
from apps.monitoring.models import WeeklyMetric
from apps.monitoring.services.monitoring_orchestrator import build_execution_records
from apps.monitoring.services.visibility_engine import calculate_visibility


def _check_nap_consistency(business, gbp_summary: dict) -> dict:
    """Compare stored Business profile fields against read-only GBP location fields."""
    if not gbp_summary.get("connected"):
        return {"available": False, "issues": [], "matches": []}

    issues: list[str] = []
    matches: list[str] = []

    biz_name = (business.name or "").strip().lower()
    gbp_name = (gbp_summary.get("location_title") or "").strip().lower()
    if gbp_name:
        if biz_name == gbp_name:
            matches.append("Business name matches exactly.")
        else:
            issues.append(
                f"Business name differs: portal='{business.name}' vs Google Business Profile='{gbp_summary.get('location_title')}'."
            )

    biz_dom = (business.normalized_domain or "").strip().lower().removeprefix("www.")
    gbp_web = (gbp_summary.get("website_uri") or "").strip().lower()
    if not gbp_web:
        issues.append("Website URL is missing on Google Business Profile.")
    elif biz_dom and biz_dom in gbp_web:
        matches.append(f"Website domain ({biz_dom}) matches Google Business Profile.")
    elif biz_dom:
        issues.append(f"Website URL mismatch: portal domain='{biz_dom}' vs GBP='{gbp_summary.get('website_uri')}'.")

    if not gbp_summary.get("phone_number"):
        issues.append("Primary phone number is missing on Google Business Profile.")
    else:
        matches.append("Phone number is listed on Google Business Profile.")

    if not gbp_summary.get("formatted_address"):
        issues.append("Storefront address is missing on Google Business Profile.")
    else:
        city_l = (business.city or "").strip().lower()
        if city_l and city_l in gbp_summary.get("formatted_address", "").lower():
            matches.append(f"City ({business.city}) matches Google Business Profile address.")
        elif city_l:
            issues.append(f"City '{business.city}' not clearly found in GBP address '{gbp_summary.get('formatted_address')}'.")

    return {"available": True, "issues": issues, "matches": matches}


def build_business_growth_context(business) -> dict:
    """Assemble structured evidence across all connected sources for `business`."""
    services = list(business.services.values_list("name", flat=True))
    aliases = list(business.aliases.values_list("alias_name", flat=True))
    competitors = list(business.competitors.filter(is_active=True).values_list("name", flat=True))

    # 1. Gemini / AI Answer Monitoring (existing tables)
    latest_run = business.monitoring_runs.order_by("-started_at").first()
    gemini_ctx = {
        "has_data": False,
        "run_id": None,
        "run_date": None,
        "mention_rate": None,
        "recommendation_rate": None,
        "citation_rate": None,
        "share_of_voice": None,
        "valid_responses": 0,
        "missed_questions": [],
        "competitor_metrics": {},
        "top_external_sources": [],
        "retrieved_only_count": 0,
        "explicit_customer_citations": 0,
        "competitor_citations": 0,
        "external_citations": 0,
    }
    if latest_run:
        records = build_execution_records(latest_run)
        vis = calculate_visibility(records, tracked_competitors=competitors)
        gm = vis.by_platform.get("gemini") or vis.overall
        if gm.valid_responses > 0:
            missed = [
                {
                    "prompt_id": r.prompt_id,
                    "question": r.prompt_text,
                    "competitors": sorted(r.competitor_mentions),
                }
                for r in records
                if r.status == "success" and r.platform == "gemini" and not r.business_mentioned
            ]
            if not missed and vis.by_platform.get("gemini") is None:
                missed = [
                    {
                        "prompt_id": g["prompt_id"],
                        "question": g["prompt_text"],
                        "competitors": g["competitors"],
                    }
                    for g in vis.competitor_gap_questions
                ]
            retrieved_count = sum(len(r.retrieved_urls) for r in records if r.status == "success")
            external_top = [
                {"domain": u["domain"], "url": u["url"], "count": u["count"]}
                for u in vis.citation_page_frequency
                if u["classification"] == "external"
            ][:8]
            gemini_ctx = {
                "has_data": True,
                "run_id": latest_run.id,
                "run_date": latest_run.started_at.date().isoformat(),
                "mention_rate": gm.brand_mention_rate.rate,
                "mention_num": gm.brand_mention_rate.numerator,
                "mention_den": gm.brand_mention_rate.denominator,
                "recommendation_rate": gm.recommendation_rate.rate,
                "recommendation_num": gm.recommendation_rate.numerator,
                "recommendation_den": gm.recommendation_rate.denominator,
                "citation_rate": gm.website_citation_rate.rate,
                "citation_num": gm.website_citation_rate.numerator,
                "citation_den": gm.website_citation_rate.denominator,
                "share_of_voice": gm.competitor_share_of_voice.rate,
                "valid_responses": gm.valid_responses,
                "missed_questions": missed[:10],
                "competitor_metrics": gm.competitor_metrics,
                "top_external_sources": external_top,
                "retrieved_only_count": retrieved_count,
                "explicit_customer_citations": vis.citation_breakdown.get("customer", 0),
                "competitor_citations": vis.citation_breakdown.get("competitor", 0),
                "external_citations": vis.citation_breakdown.get("external", 0),
            }

    # 2. Google Search Console (Organic & Generative AI kept separate)
    gsc = get_gsc_dashboard_summary(business)
    gsc_organic_ctx = {
        "connected": gsc["connected"],
        "has_data": gsc["connected"] and gsc["organic"]["has_data"],
        "site_url": gsc.get("site_url", ""),
        "data_start_date": gsc["data_start_date"].isoformat() if gsc.get("data_start_date") else None,
        "data_end_date": gsc["data_end_date"].isoformat() if gsc.get("data_end_date") else None,
        "last_synced_at": gsc["last_synced_at"].isoformat() if gsc.get("last_synced_at") else None,
        "clicks": gsc["organic"]["clicks"] if gsc["connected"] else 0,
        "impressions": gsc["organic"]["impressions"] if gsc["connected"] else 0,
        "ctr": gsc["organic"]["ctr"] if gsc["connected"] else None,
        "avg_position": gsc["organic"]["avg_position"] if gsc["connected"] else None,
        "top_queries": gsc.get("top_queries", [])[:10],
        "top_pages": gsc.get("top_pages", [])[:10],
        "high_imp_low_ctr_pages": gsc.get("high_imp_low_ctr_pages", [])[:8],
    }
    gsc_genai_ctx = {
        "connected": gsc["connected"],
        "has_data": gsc["connected"] and gsc["generative_ai"]["has_data"],
        "clicks": gsc["generative_ai"]["clicks"] if gsc["connected"] else 0,
        "impressions": gsc["generative_ai"]["impressions"] if gsc["connected"] else 0,
        "ctr": gsc["generative_ai"]["ctr"] if gsc["connected"] else None,
        "top_pages": gsc.get("genai_pages", [])[:10],
        "note": gsc.get("genai_note", ""),
    }

    # 3. Google Business Profile (Read-Only)
    gbp = get_gbp_dashboard_summary(business)
    gbp_ctx = {
        "connected": gbp["connected"],
        "location_title": gbp.get("location_title", ""),
        "primary_category": gbp.get("primary_category", ""),
        "data_start_date": gbp["data_start_date"].isoformat() if gbp.get("data_start_date") else None,
        "data_end_date": gbp["data_end_date"].isoformat() if gbp.get("data_end_date") else None,
        "last_synced_at": gbp["last_synced_at"].isoformat() if gbp.get("last_synced_at") else None,
        "total_impressions": gbp.get("total_impressions") if gbp["connected"] else None,
        "search_impressions": gbp.get("search_impressions") if gbp["connected"] else None,
        "maps_impressions": gbp.get("maps_impressions") if gbp["connected"] else None,
        "website_clicks": gbp.get("website_clicks") if gbp["connected"] else None,
        "call_clicks": gbp.get("call_clicks") if gbp["connected"] else None,
        "direction_requests": gbp.get("direction_requests") if gbp["connected"] else None,
        "completeness_score": gbp.get("completeness_score") if gbp["connected"] else None,
        "missing_fields": (gbp.get("completeness_details") or {}).get("missing_labels", []) if gbp["connected"] else [],
        "top_keywords": [
            {"keyword": kw.keyword, "display_impressions": kw.display_impressions}
            for kw in gbp.get("keywords", [])[:10]
        ],
        "consistency": _check_nap_consistency(business, gbp),
    }

    # 4. Existing targets & tasks
    active_targets = list(
        GrowthTarget.objects.filter(business=business)
        .exclude(status=GrowthTarget.STATUS_REJECTED)
        .values("id", "title", "data_source", "baseline_label", "target_label", "status")[:10]
    )
    completed_tasks = list(
        GrowthTask.objects.filter(business=business, status=GrowthTask.STATUS_COMPLETED)
        .order_by("-completed_at")
        .values("id", "title", "category", "completed_at")[:10]
    )

    sources_available = ["business_profile"]
    if gemini_ctx["has_data"]:
        sources_available.append("gemini_geo")
    if gsc_organic_ctx["has_data"]:
        sources_available.append("search_console_organic")
    if gsc_genai_ctx["has_data"]:
        sources_available.append("search_console_genai")
    if gbp_ctx["connected"]:
        sources_available.append("google_business_profile")

    # Quick historical trend direction for Gemini
    recent_wm = list(
        WeeklyMetric.objects.filter(
            business=business, platform=WeeklyMetric.PLATFORM_GEMINI
        ).order_by("-week_start", "-calculated_at")[:2]
    )
    gemini_trend = None
    if len(recent_wm) == 2 and recent_wm[0].brand_mention_rate is not None and recent_wm[1].brand_mention_rate is not None:
        gemini_trend = round(recent_wm[0].brand_mention_rate - recent_wm[1].brand_mention_rate, 1)
    gemini_ctx["mention_trend_pp"] = gemini_trend

    return {
        "business": {
            "id": business.id,
            "name": business.name,
            "website_url": business.website_url,
            "normalized_domain": business.normalized_domain,
            "category": business.category,
            "city": business.city,
            "state": business.state,
            "country": business.country,
            "location": business.location_label(),
            "contact_email": business.contact_email,
            "description": business.description,
            "services": services,
            "aliases": aliases,
            "competitors": competitors,
        },
        "gemini": gemini_ctx,
        "gsc_organic": gsc_organic_ctx,
        "gsc_genai": gsc_genai_ctx,
        "gbp": gbp_ctx,
        "active_targets": active_targets,
        "completed_tasks": [
            {
                "id": t["id"],
                "title": t["title"],
                "category": t["category"],
                "completed_at": t["completed_at"].date().isoformat() if t["completed_at"] else None,
            }
            for t in completed_tasks
        ],
        "sources_available": sources_available,
    }
