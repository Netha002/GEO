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

    oa_bucket = visibility.by_platform.get("openai")
    gm_bucket = visibility.by_platform.get("gemini")
    platform_svg = build_platform_comparison_svg(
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

    # Evidence-backed improvement opportunities derived strictly from observed period data
    opportunities = _derive_factual_opportunities(
        business=business,
        visibility=visibility,
        missing_questions=missing_questions,
        oa_bucket=oa_bucket,
        gm_bucket=gm_bucket,
    )

    overall = visibility.overall
    exec_summary = _build_executive_summary(
        business=business,
        period_label=f"{calendar.month_name[month]} {year}",
        run_count=len(runs),
        overall=overall,
        oa_bucket=oa_bucket,
        gm_bucket=gm_bucket,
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
        "reporting_period": {
            "year": year,
            "month": month,
            "label": f"{calendar.month_name[month]} {year}",
            "start": period_start.isoformat(),
            "end": period_end.isoformat(),
            "monitoring_runs_count": len(runs),
        },
        "methodology_version": visibility.methodology_version,
        "disclaimer": (
            "Metrics in this report reflect controlled API-generated responses from OpenAI Responses API "
            "(web_search) and Google Gemini API (Google Search grounding) executed on your approved benchmark "
            "questions. They do not measure private global ChatGPT/Gemini conversations or worldwide search impressions."
        ),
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
    }


def _build_executive_summary(business, period_label, run_count, overall, oa_bucket, gm_bucket) -> str:
    if overall.valid_responses == 0:
        return (
            f"No valid monitoring responses were recorded for {business.name} during {period_label}. "
            "Run a monitoring sweep with approved benchmark questions to generate visibility baselines."
        )
    bm = f"{overall.brand_mention_rate.rate:.1f}%" if overall.brand_mention_rate.rate is not None else "N/A"
    wc = f"{overall.website_citation_rate.rate:.1f}%" if overall.website_citation_rate.rate is not None else "N/A"
    rc = f"{overall.recommendation_rate.rate:.1f}%" if overall.recommendation_rate.rate is not None else "N/A"
    sov = f"{overall.competitor_share_of_voice.rate:.1f}%" if overall.competitor_share_of_voice.rate is not None else "N/A"
    oa_bm = f"{oa_bucket.brand_mention_rate.rate:.1f}%" if (oa_bucket and oa_bucket.brand_mention_rate.rate is not None) else "N/A"
    gm_bm = f"{gm_bucket.brand_mention_rate.rate:.1f}%" if (gm_bucket and gm_bucket.brand_mention_rate.rate is not None) else "N/A"

    return (
        f"Across {run_count} monitoring run(s) and {overall.valid_responses} valid AI responses in {period_label} "
        f"({overall.failed_executions} failed executions excluded from rate denominators), {business.name} achieved an "
        f"overall Brand Mention Rate of {bm} ({overall.brand_mention_rate.numerator}/{overall.brand_mention_rate.denominator}), "
        f"a Website Citation Rate of {wc} ({overall.website_citation_rate.numerator}/{overall.website_citation_rate.denominator} searchable responses), "
        f"a Positive Recommendation Rate of {rc}, and a Competitor Share of Voice of {sov}. "
        f"Platform breakdown: OpenAI mention rate was {oa_bm} vs Gemini mention rate of {gm_bm}."
    )


def _derive_factual_opportunities(business, visibility, missing_questions, oa_bucket, gm_bucket) -> list[str]:
    opportunities: list[str] = []
    overall = visibility.overall

    if overall.valid_responses == 0:
        return ["Execute at least one full monitoring run across OpenAI and Gemini to establish measurable GEO baselines."]

    if missing_questions:
        sample_q = missing_questions[0]["question"]
        opportunities.append(
            f"Address {len(missing_questions)} benchmark question(s) where {business.name} did not appear "
            f'(e.g., "{sample_q}") by publishing dedicated, structured service and location landing pages on {business.normalized_domain}.'
        )

    if overall.website_citation_rate.rate is not None and overall.website_citation_rate.rate < 30.0:
        opportunities.append(
            f"Website Citation Rate is {overall.website_citation_rate.rate:.1f}% "
            f"({overall.website_citation_rate.numerator}/{overall.website_citation_rate.denominator}). "
            f"Strengthen factual, crawlable service descriptions, clear FAQ markup, and verified location pages on {business.normalized_domain}."
        )

    if overall.brand_mention_rate.rate and overall.recommendation_rate.rate is not None:
        gap = overall.brand_mention_rate.rate - overall.recommendation_rate.rate
        if gap >= 15.0:
            opportunities.append(
                f"Brand mentions ({overall.brand_mention_rate.rate:.1f}%) exceed positive recommendations "
                f"({overall.recommendation_rate.rate:.1f}%) by {gap:.1f} percentage points. "
                "Highlight differentiators, clinical/industry accreditations, and verified customer outcomes to convert neutral mentions into recommendations."
            )

    if oa_bucket and gm_bucket and oa_bucket.brand_mention_rate.rate is not None and gm_bucket.brand_mention_rate.rate is not None:
        diff = oa_bucket.brand_mention_rate.rate - gm_bucket.brand_mention_rate.rate
        if abs(diff) >= 15.0:
            lagging = "Gemini" if diff > 0 else "OpenAI"
            opportunities.append(
                f"Notable cross-platform gap detected: {lagging} trails by {abs(diff):.1f} percentage points in Brand Mention Rate. "
                "Inspect frequently cited external sources on that platform to prioritize authoritative third-party listings."
            )

    external_top = [u for u in visibility.citation_page_frequency if u["classification"] == "external"][:3]
    if external_top:
        domains = ", ".join(sorted({u["domain"] for u in external_top}))
        opportunities.append(
            f"External domains frequently cited by AI search engines in your category include {domains}. "
            f"Verify that {business.name}'s profile, services, and address details are accurate and complete on those directories."
        )

    return opportunities or [
        "Maintain weekly benchmark monitoring to track citation stability and detect emerging competitor gains early."
    ]
