"""Compiles all 14 Monthly GEO Report sections strictly from stored database monitoring results."""
from __future__ import annotations

import calendar
from collections import Counter, defaultdict
from datetime import date, datetime, time
from django.utils import timezone

from apps.businesses.models import Business
from apps.monitoring.models import (
    BrandMention,
    Citation,
    MonitoringRun,
    ProviderExecution,
    WeeklyMetric,
)
from apps.monitoring.services.visibility_engine import METHODOLOGY_VERSION, calculate_visibility
from apps.monitoring.services.monitoring_orchestrator import build_execution_records
from apps.reports.services.chart_svg import build_platform_comparison_svg, build_trend_line_svg


def build_monthly_report_payload(business: Business, year: int, month: int) -> dict:
    """Aggregate real monitoring runs within [month_start, month_end] into a structured report payload."""
    last_day = calendar.monthrange(year, month)[1]
    period_start = date(year, month, 1)
    period_end = date(year, month, last_day)
    tz = timezone.get_current_timezone()
    start_dt = timezone.make_aware(datetime.combine(period_start, time.min), tz)
    end_dt = timezone.make_aware(datetime.combine(period_end, time.max), tz)

    runs = list(
        MonitoringRun.objects.filter(
            business=business,
            started_at__gte=start_dt,
            started_at__lte=end_dt,
        )
        .select_related("prompt_set_version")
        .order_by("started_at")
    )

    all_records = []
    for run in runs:
        all_records.extend(build_execution_records(run))

    tracked_competitors = list(business.competitors.filter(is_active=True).values_list("name", flat=True))
    visibility = calculate_visibility(
        all_records,
        tracked_competitors=tracked_competitors,
        methodology_version=METHODOLOGY_VERSION,
    )

    # Questions where business appeared vs did not appear
    by_prompt: dict[str, dict] = {}
    for rec in all_records:
        if rec.status != ProviderExecution.STATUS_SUCCESS:
            continue
        entry = by_prompt.setdefault(
            rec.prompt_text,
            {
                "question": rec.prompt_text,
                "platforms_mentioned": set(),
                "platforms_recommended": set(),
                "platforms_cited": set(),
                "competitors_seen": set(),
            },
        )
        if rec.business_mentioned:
            entry["platforms_mentioned"].add(rec.platform)
        if rec.business_recommended:
            entry["platforms_recommended"].add(rec.platform)
        if rec.customer_domain_cited:
            entry["platforms_cited"].add(rec.platform)
        entry["competitors_seen"].update(rec.competitor_mentions)

    appeared_questions = []
    missing_questions = []
    for item in by_prompt.values():
        serialized = {
            "question": item["question"],
            "platforms_mentioned": sorted(item["platforms_mentioned"]),
            "platforms_recommended": sorted(item["platforms_recommended"]),
            "platforms_cited": sorted(item["platforms_cited"]),
            "competitors_seen": sorted(item["competitors_seen"]),
        }
        if serialized["platforms_mentioned"]:
            appeared_questions.append(serialized)
        else:
            missing_questions.append(serialized)

    # Brand sentiment breakdown across valid executions in period
    sentiment_counts = Counter()
    for m in BrandMention.objects.filter(
        monitoring_run__in=runs,
        entity_type=BrandMention.ENTITY_BUSINESS,
    ):
        sentiment_counts[m.sentiment] += 1

    # Historical weekly trend snapshots (latest 8 snapshots up to period_end, chronological order)
    weekly_snapshots = list(
        reversed(
            list(
                WeeklyMetric.objects.filter(
                    business=business,
                    platform=WeeklyMetric.PLATFORM_OVERALL,
                    week_start__lte=period_end,
                ).order_by("-week_start", "-calculated_at")[:8]
            )
        )
    )

    trend_labels = [w.week_start.strftime("%d %b") for w in weekly_snapshots]
    trend_series = [
        {"name": "Mention Rate", "color": "#2563eb", "values": [w.brand_mention_rate for w in weekly_snapshots]},
        {"name": "Citation Rate", "color": "#059669", "values": [w.website_citation_rate for w in weekly_snapshots]},
        {"name": "Recommendation Rate", "color": "#d97706", "values": [w.recommendation_rate for w in weekly_snapshots]},
    ]
    trend_svg = build_trend_line_svg(trend_labels, trend_series, title="Historical AI Visibility Trend (%)")

    # Build dynamic disclaimer & copy based on enabled or actually-used AI providers
    from apps.monitoring.services.provider_availability import is_provider_admin_enabled

    oa_bucket = visibility.by_platform.get("openai")
    gm_bucket = visibility.by_platform.get("gemini")
    show_openai_in_report = bool(oa_bucket and oa_bucket.valid_responses > 0) or is_provider_admin_enabled("openai")
    show_gemini_in_report = bool(gm_bucket and gm_bucket.valid_responses > 0) or is_provider_admin_enabled("gemini")

    platform_svg = (
        build_platform_comparison_svg(
            openai_metrics={
                "brand_mention_rate": oa_bucket.brand_mention_rate.rate if oa_bucket else None,
                "website_citation_rate": oa_bucket.website_citation_rate.rate if oa_bucket else None,
                "recommendation_rate": oa_bucket.recommendation_rate.rate if oa_bucket else None,
                "competitor_share_of_voice": oa_bucket.competitor_share_of_voice.rate if oa_bucket else None,
            },
            gemini_metrics={
                "brand_mention_rate": gm_bucket.brand_mention_rate.rate if gm_bucket else None,
                "website_citation_rate": gm_bucket.website_citation_rate.rate if gm_bucket else None,
                "recommendation_rate": gm_bucket.recommendation_rate.rate if gm_bucket else None,
                "competitor_share_of_voice": gm_bucket.competitor_share_of_voice.rate if gm_bucket else None,
            },
        )
        if show_openai_in_report
        else ""
    )

    active_provider_phrases = []
    if show_gemini_in_report:
        active_provider_phrases.append("Google Gemini API (Google Search grounding)")
    if show_openai_in_report:
        active_provider_phrases.append("OpenAI Responses API (web_search)")
    provider_phrase = " and ".join(active_provider_phrases) or "configured AI providers"
    disclaimer_text = (
        f"Metrics in this report reflect controlled API-generated responses from {provider_phrase} "
        "executed on your benchmark questions. They do not measure private consumer AI conversations or worldwide search impressions."
    )

    # Evidence-backed improvement opportunities derived strictly from observed period data
    opportunities = _derive_factual_opportunities(
        business=business,
        visibility=visibility,
        missing_questions=missing_questions,
        oa_bucket=oa_bucket,
        gm_bucket=gm_bucket,
        show_openai=show_openai_in_report,
    )

    overall = visibility.overall
    exec_summary = _build_executive_summary(
        business=business,
        period_label=f"{calendar.month_name[month]} {year}",
        run_count=len(runs),
        overall=overall,
        oa_bucket=oa_bucket,
        gm_bucket=gm_bucket,
        show_openai=show_openai_in_report,
    )

    return {
        "business": {
            "name": business.name,
            "website_url": business.website_url,
            "normalized_domain": business.normalized_domain,
            "category": business.category,
            "location": business.location_label(),
            "contact_email": business.contact_email,
            "services": list(business.services.values_list("name", flat=True)),
            "is_demo_data": business.is_demo_data,
        },
        "is_mock_data": any(getattr(r, "is_mock", False) for r in runs),
        "reporting_period": {
            "year": year,
            "month": month,
            "label": f"{calendar.month_name[month]} {year}",
            "start": period_start.isoformat(),
            "end": period_end.isoformat(),
            "monitoring_runs_count": len(runs),
        },
        "methodology_version": visibility.methodology_version,
        "disclaimer": disclaimer_text,
        "show_openai": show_openai_in_report,
        "executive_summary": exec_summary,
        "overall_visibility": overall.to_dict(),
        "openai_performance": oa_bucket.to_dict() if oa_bucket else None,
        "gemini_performance": gm_bucket.to_dict() if gm_bucket else None,
        "brand_mention_analysis": {
            "recommended_count": sentiment_counts.get(BrandMention.SENTIMENT_RECOMMENDED, 0),
            "neutral_count": sentiment_counts.get(BrandMention.SENTIMENT_NEUTRAL, 0),
            "negative_count": sentiment_counts.get(BrandMention.SENTIMENT_NEGATIVE, 0),
        },
        "citation_analysis": {
            "breakdown": visibility.citation_breakdown,
            "top_urls": visibility.citation_page_frequency[:15],
        },
        "competitor_comparison": overall.competitor_metrics,
        "appeared_questions": appeared_questions,
        "missing_questions": missing_questions,
        "competitor_gap_questions": visibility.competitor_gap_questions,
        "historical_trend": {
            "labels": trend_labels,
            "series": trend_series,
            "svg": trend_svg,
        },
        "platform_comparison_svg": platform_svg,
        "improvement_opportunities": opportunities,
        **_build_optional_unified_sections(business, period_start, period_end, start_dt, end_dt),
    }


def _build_optional_unified_sections(business: Business, period_start: date, period_end: date, start_dt, end_dt) -> dict:
    """Add strictly source-separated Search Console, GBP, and completed Growth Tasks sections when available."""
    sections: dict = {
        "search_console_summary": None,
        "business_profile_summary": None,
        "growth_tasks_completed": [],
        "natural_variation_disclaimer": (
            "Search traffic, Google AI features, and AI-generated answers can vary naturally over time. "
            "Observed changes after completing a task do not by themselves prove causation."
        ),
    }
    try:
        from apps.google_integrations.models import (
            BusinessProfileDailyMetric,
            BusinessProfileLocationMapping,
            SearchConsoleDailyMetric,
            SearchConsolePropertyMapping,
        )

        gsc_map = SearchConsolePropertyMapping.objects.filter(business=business, is_active=True).first()
        if gsc_map:
            def _agg_scope(scope: str):
                rows = list(
                    SearchConsoleDailyMetric.objects.filter(
                        business=business,
                        scope=scope,
                        search_type="web",
                        metric_date__gte=period_start,
                        metric_date__lte=period_end,
                    )
                )
                if not rows:
                    return {"has_data": False, "clicks": 0, "impressions": 0, "ctr": None}
                clicks = sum(r.clicks for r in rows)
                imps = sum(r.impressions for r in rows)
                return {
                    "has_data": True,
                    "clicks": clicks,
                    "impressions": imps,
                    "ctr": round((clicks / imps) * 100.0, 2) if imps else 0.0,
                }

            sections["search_console_summary"] = {
                "site_url": gsc_map.site_url,
                "date_range": f"{period_start.isoformat()} to {period_end.isoformat()}",
                "organic": _agg_scope(SearchConsoleDailyMetric.SCOPE_OVERALL),
                "generative_ai": _agg_scope(SearchConsoleDailyMetric.SCOPE_GENAI),
            }

        gbp_map = BusinessProfileLocationMapping.objects.filter(business=business, is_active=True).first()
        if gbp_map:
            gbp_rows = list(
                BusinessProfileDailyMetric.objects.filter(
                    business=business,
                    metric_date__gte=period_start,
                    metric_date__lte=period_end,
                )
            )
            if gbp_rows:
                imp_types = {
                    BusinessProfileDailyMetric.METRIC_DESKTOP_MAPS,
                    BusinessProfileDailyMetric.METRIC_DESKTOP_SEARCH,
                    BusinessProfileDailyMetric.METRIC_MOBILE_MAPS,
                    BusinessProfileDailyMetric.METRIC_MOBILE_SEARCH,
                }
                def _sum_types(tset):
                    vals = [r.value for r in gbp_rows if r.metric_type in tset and r.value is not None]
                    return sum(vals) if vals else None
                sections["business_profile_summary"] = {
                    "location_title": gbp_map.location_title or gbp_map.location_name,
                    "total_impressions": _sum_types(imp_types),
                    "website_clicks": _sum_types({BusinessProfileDailyMetric.METRIC_WEBSITE_CLICKS}),
                    "call_clicks": _sum_types({BusinessProfileDailyMetric.METRIC_CALL_CLICKS}),
                    "direction_requests": _sum_types({BusinessProfileDailyMetric.METRIC_DIRECTION_REQUESTS}),
                    "completeness_score": gbp_map.completeness_score,
                }
    except Exception:
        pass

    try:
        from apps.growth.models import GrowthTask

        completed = list(
            GrowthTask.objects.filter(
                business=business,
                status=GrowthTask.STATUS_COMPLETED,
                completed_at__gte=start_dt,
                completed_at__lte=end_dt,
            ).order_by("completed_at")
        )
        sections["growth_tasks_completed"] = [
            {
                "title": t.title,
                "category": t.get_category_display(),
                "completed_at": t.completed_at.strftime("%Y-%m-%d") if t.completed_at else "",
                "change_summary": t.change_summary,
            }
            for t in completed
        ]
    except Exception:
        pass

    return sections


def _build_executive_summary(business, period_label, run_count, overall, oa_bucket, gm_bucket, show_openai: bool = True) -> str:
    if overall.valid_responses == 0:
        return (
            f"No valid monitoring responses were recorded for {business.name} during {period_label}. "
            "Run a visibility check with your benchmark questions to generate visibility baselines."
        )
    bm = f"{overall.brand_mention_rate.rate:.1f}%" if overall.brand_mention_rate.rate is not None else "N/A"
    wc = f"{overall.website_citation_rate.rate:.1f}%" if overall.website_citation_rate.rate is not None else "N/A"
    rc = f"{overall.recommendation_rate.rate:.1f}%" if overall.recommendation_rate.rate is not None else "N/A"
    sov = f"{overall.competitor_share_of_voice.rate:.1f}%" if overall.competitor_share_of_voice.rate is not None else "N/A"
    gm_bm = f"{gm_bucket.brand_mention_rate.rate:.1f}%" if (gm_bucket and gm_bucket.brand_mention_rate.rate is not None) else "N/A"
    if show_openai:
        oa_bm = f"{oa_bucket.brand_mention_rate.rate:.1f}%" if (oa_bucket and oa_bucket.brand_mention_rate.rate is not None) else "N/A"
        platform_line = f"Platform breakdown: OpenAI mention rate was {oa_bm} vs Gemini mention rate of {gm_bm}."
    else:
        platform_line = f"Google Gemini mention rate was {gm_bm}."

    return (
        f"Across {run_count} monitoring run(s) and {overall.valid_responses} valid AI responses in {period_label} "
        f"({overall.failed_executions} failed executions excluded from rate denominators), {business.name} achieved an "
        f"overall Brand Mention Rate of {bm} ({overall.brand_mention_rate.numerator}/{overall.brand_mention_rate.denominator}), "
        f"a Website Citation Rate of {wc} ({overall.website_citation_rate.numerator}/{overall.website_citation_rate.denominator} searchable responses), "
        f"a Positive Recommendation Rate of {rc}, and a Competitor Share of Voice of {sov}. "
        f"{platform_line}"
    )


def _derive_factual_opportunities(business, visibility, missing_questions, oa_bucket, gm_bucket, show_openai: bool | None = None) -> list[str]:
    """Generate plain-English, evidence-based suggestions with no guaranteed ranking claims."""
    opportunities: list[str] = []
    overall = visibility.overall

    if show_openai is None:
        from apps.monitoring.services.provider_availability import is_provider_admin_enabled
        show_openai = bool(oa_bucket and oa_bucket.valid_responses > 0) or is_provider_admin_enabled("openai")

    if overall.valid_responses == 0:
        provider_label = "OpenAI and Google Gemini" if show_openai else "Google Gemini"
        return [f"Run your first visibility check on {provider_label} to collect baseline results for your business."]

    if missing_questions:
        sample_q = missing_questions[0]["question"]
        opportunities.append(
            f"Your business did not appear in {len(missing_questions)} question(s) tested "
            f'(for example: "{sample_q}"). Consider adding a clear page or section on {business.normalized_domain} '
            "that directly answers those customer questions with your services and location."
        )

    if overall.website_citation_rate.rate is not None and overall.website_citation_rate.rate < 30.0:
        opportunities.append(
            f"Your website was linked in {overall.website_citation_rate.numerator} of "
            f"{overall.website_citation_rate.denominator} searchable answers ({overall.website_citation_rate.rate:.1f}%). "
            f"Adding clear, up-to-date service details, common customer questions, and location information on "
            f"{business.normalized_domain} may make it easier for AI assistants to reference your site (visibility is not guaranteed)."
        )

    if overall.brand_mention_rate.rate and overall.recommendation_rate.rate is not None:
        gap = overall.brand_mention_rate.rate - overall.recommendation_rate.rate
        if gap >= 15.0:
            opportunities.append(
                f"AI answers mentioned {business.name} in {overall.brand_mention_rate.rate:.1f}% of valid replies, "
                f"but actively recommended it in {overall.recommendation_rate.rate:.1f}%. "
                "Publishing clear strengths such as credentials, awards, specialties, and verified customer reviews "
                "can help explain why customers choose you."
            )

    if oa_bucket and gm_bucket and oa_bucket.brand_mention_rate.rate is not None and gm_bucket.brand_mention_rate.rate is not None:
        diff = oa_bucket.brand_mention_rate.rate - gm_bucket.brand_mention_rate.rate
        if abs(diff) >= 15.0:
            lagging = "Google Gemini" if diff > 0 else "OpenAI"
            leading = "OpenAI" if diff > 0 else "Google Gemini"
            opportunities.append(
                f"You appeared less often on {lagging} than on {leading} (a {abs(diff):.1f}-point difference in this check). "
                f"Reviewing the websites {lagging} linked to for those questions can highlight where to keep your public business listings accurate."
            )

    external_top = [u for u in visibility.citation_page_frequency if u["classification"] == "external"][:3]
    if external_top:
        domains = ", ".join(sorted({u["domain"] for u in external_top}))
        opportunities.append(
            f"AI answers frequently linked to these external sites in your results: {domains}. "
            f"Check that {business.name}'s profile, services, hours, and contact details are accurate and complete there."
        )

    return opportunities or [
        "No major gaps stood out in this check. Keep monitoring regularly to notice changes or new competitors early."
    ]
