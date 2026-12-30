"""Before-and-after progress tracking for completed GrowthTasks.

Compares captured baseline metrics against strictly post-completion monitoring runs
and daily Google Search Console / Google Business Profile records.
Never claims causation from correlation alone.
"""
from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from apps.google_integrations.models import (
    BusinessProfileDailyMetric,
    SearchConsoleDailyMetric,
)
from apps.google_integrations.services.gbp_sync_service import get_gbp_dashboard_summary
from apps.google_integrations.services.gsc_sync_service import get_gsc_dashboard_summary
from apps.growth.models import GrowthTask
from apps.monitoring.services.monitoring_orchestrator import build_execution_records
from apps.monitoring.services.visibility_engine import calculate_visibility

NATURAL_VARIATION_DISCLAIMER = (
    "Search traffic, Google AI features, and AI-generated answers can vary naturally over time. "
    "Observed changes after completing a task do not by themselves prove causation."
)


def capture_business_baseline(
    business,
    *,
    target_page_url: str = "",
    linked_prompt_ids: list[int] | None = None,
    timing: str = "before_work",
) -> dict:
    """Snapshot current measured metrics across all connected sources (tagged with capture timing)."""
    now = timezone.now()
    snapshot: dict = {
        "captured_at": now.isoformat(),
        "baseline_timing": timing,
        "target_page_url": target_page_url or "",
        "linked_prompt_ids": list(linked_prompt_ids or []),
        "gemini": None,
        "gsc_organic": None,
        "gsc_genai": None,
        "gbp": None,
    }

    latest_run = business.monitoring_runs.order_by("-started_at").first()
    if latest_run:
        records = build_execution_records(latest_run)
        comps = list(business.competitors.filter(is_active=True).values_list("name", flat=True))
        vis = calculate_visibility(records, tracked_competitors=comps)
        gm = vis.by_platform.get("gemini") or vis.overall
        snapshot["gemini"] = {
            "run_id": latest_run.id,
            "run_at": latest_run.started_at.isoformat(),
            "mention_rate": gm.brand_mention_rate.rate,
            "recommendation_rate": gm.recommendation_rate.rate,
            "citation_rate": gm.website_citation_rate.rate,
        }

    gsc = get_gsc_dashboard_summary(business)
    if gsc["connected"]:
        if gsc["organic"]["has_data"]:
            snapshot["gsc_organic"] = {
                "clicks": gsc["organic"]["clicks"],
                "impressions": gsc["organic"]["impressions"],
                "ctr": gsc["organic"]["ctr"],
                "data_end_date": gsc["data_end_date"].isoformat() if gsc.get("data_end_date") else None,
            }
        if gsc["generative_ai"]["has_data"]:
            snapshot["gsc_genai"] = {
                "clicks": gsc["generative_ai"]["clicks"],
                "impressions": gsc["generative_ai"]["impressions"],
                "ctr": gsc["generative_ai"]["ctr"],
                "data_end_date": gsc["data_end_date"].isoformat() if gsc.get("data_end_date") else None,
            }

    gbp = get_gbp_dashboard_summary(business)
    if gbp["connected"]:
        snapshot["gbp"] = {
            "total_impressions": gbp["total_impressions"],
            "website_clicks": gbp["website_clicks"],
            "call_clicks": gbp["call_clicks"],
            "direction_requests": gbp["direction_requests"],
            "data_end_date": gbp["data_end_date"].isoformat() if gbp.get("data_end_date") else None,
        }

    return snapshot


def _delta(after, before):
    if after is None or before is None:
        return None
    return round(after - before, 2)


def evaluate_task_progress(task: GrowthTask) -> dict:
    """Compare a completed task's baseline snapshot with subsequent data (kept strictly separate by source)."""
    base = task.baseline_snapshot or {}
    comp_dt = task.completed_at or task.updated_at
    comp_date = comp_dt.date() if comp_dt else timezone.localdate()

    # 1. Gemini post-completion run
    gemini_cmp = {"available": False, "before": base.get("gemini"), "after": None, "deltas": {}}
    after_run = (
        task.business.monitoring_runs.filter(started_at__gt=comp_dt)
        .order_by("-started_at")
        .first()
        if comp_dt
        else None
    )
    if after_run:
        records = build_execution_records(after_run)
        comps = list(task.business.competitors.filter(is_active=True).values_list("name", flat=True))
        vis = calculate_visibility(records, tracked_competitors=comps)
        gm = vis.by_platform.get("gemini") or vis.overall
        after_g = {
            "run_id": after_run.id,
            "run_at": after_run.started_at.isoformat(),
            "mention_rate": gm.brand_mention_rate.rate,
            "recommendation_rate": gm.recommendation_rate.rate,
            "citation_rate": gm.website_citation_rate.rate,
        }
        before_g = base.get("gemini") or {}
        gemini_cmp = {
            "available": True,
            "before": before_g or None,
            "after": after_g,
            "deltas": {
                "mention_rate": _delta(after_g["mention_rate"], before_g.get("mention_rate")),
                "recommendation_rate": _delta(after_g["recommendation_rate"], before_g.get("recommendation_rate")),
                "citation_rate": _delta(after_g["citation_rate"], before_g.get("citation_rate")),
            },
        }

    # 2. Search Console Organic post-completion daily metrics
    def _gsc_post(scope: str, key: str):
        rows = list(
            SearchConsoleDailyMetric.objects.filter(
                business=task.business,
                scope=scope,
                search_type="web",
                metric_date__gt=comp_date,
            )
        )
        if not rows:
            return {"available": False, "before": base.get(key), "after": None, "deltas": {}}
        clicks = sum(r.clicks for r in rows)
        imps = sum(r.impressions for r in rows)
        after_obj = {"clicks": clicks, "impressions": imps, "days": len(rows)}
        before_obj = base.get(key) or {}
        return {
            "available": True,
            "before": before_obj or None,
            "after": after_obj,
            "deltas": {
                "clicks": _delta(clicks, before_obj.get("clicks")),
                "impressions": _delta(imps, before_obj.get("impressions")),
            },
        }

    gsc_org_cmp = _gsc_post(SearchConsoleDailyMetric.SCOPE_OVERALL, "gsc_organic")
    gsc_genai_cmp = _gsc_post(SearchConsoleDailyMetric.SCOPE_GENAI, "gsc_genai")

    # 3. Google Business Profile post-completion daily metrics
    gbp_rows = list(
        BusinessProfileDailyMetric.objects.filter(
            business=task.business,
            metric_date__gt=comp_date,
        )
    )
    gbp_cmp = {"available": False, "before": base.get("gbp"), "after": None, "deltas": {}}
    if gbp_rows:
        imp_types = {
            BusinessProfileDailyMetric.METRIC_DESKTOP_MAPS,
            BusinessProfileDailyMetric.METRIC_DESKTOP_SEARCH,
            BusinessProfileDailyMetric.METRIC_MOBILE_MAPS,
            BusinessProfileDailyMetric.METRIC_MOBILE_SEARCH,
        }
        def _agg(mtypes):
            vals = [r.value for r in gbp_rows if r.metric_type in mtypes and r.value is not None]
            return sum(vals) if vals else None

        after_gbp = {
            "total_impressions": _agg(imp_types),
            "website_clicks": _agg({BusinessProfileDailyMetric.METRIC_WEBSITE_CLICKS}),
            "call_clicks": _agg({BusinessProfileDailyMetric.METRIC_CALL_CLICKS}),
            "direction_requests": _agg({BusinessProfileDailyMetric.METRIC_DIRECTION_REQUESTS}),
        }
        before_gbp = base.get("gbp") or {}
        gbp_cmp = {
            "available": True,
            "before": before_gbp or None,
            "after": after_gbp,
            "deltas": {
                "total_impressions": _delta(after_gbp["total_impressions"], before_gbp.get("total_impressions")),
                "website_clicks": _delta(after_gbp["website_clicks"], before_gbp.get("website_clicks")),
                "call_clicks": _delta(after_gbp["call_clicks"], before_gbp.get("call_clicks")),
                "direction_requests": _delta(after_gbp["direction_requests"], before_gbp.get("direction_requests")),
            },
        }

    any_after = any(c["available"] for c in (gemini_cmp, gsc_org_cmp, gsc_genai_cmp, gbp_cmp))
    status_summary = (
        "Subsequent post-completion data recorded."
        if any_after
        else "Awaiting subsequent monitoring run or Google sync after completion date."
    )

    return {
        "task": task,
        "has_subsequent_data": any_after,
        "status_summary": status_summary,
        "gemini": gemini_cmp,
        "gsc_organic": gsc_org_cmp,
        "gsc_genai": gsc_genai_cmp,
        "gbp": gbp_cmp,
        "disclaimer": NATURAL_VARIATION_DISCLAIMER,
    }


def build_progress_summary(business) -> list[dict]:
    """Evaluate all completed tasks for `business`."""
    tasks = list(
        GrowthTask.objects.filter(business=business, status=GrowthTask.STATUS_COMPLETED)
        .order_by("-completed_at", "-updated_at")
    )
    return [evaluate_task_progress(t) for t in tasks]
