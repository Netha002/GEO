"""Data-driven business target generation from real stored baselines."""
from __future__ import annotations

from apps.growth.models import (
    DATA_SOURCE_GBP,
    DATA_SOURCE_GEMINI,
    DATA_SOURCE_GSC_GENAI,
    DATA_SOURCE_GSC_ORGANIC,
    PRIORITY_HIGH,
    PRIORITY_MEDIUM,
    GrowthTarget,
)
from apps.growth.services.context_builder import build_business_growth_context


def generate_suggested_targets(business, actor) -> list[GrowthTarget]:
    """Create evidence-backed GrowthTarget suggestions strictly from measured baselines."""
    ctx = build_business_growth_context(business)
    created: list[GrowthTarget] = []

    existing_keys = set(
        GrowthTarget.objects.filter(business=business)
        .exclude(status=GrowthTarget.STATUS_REJECTED)
        .values_list("metric_key", flat=True)
    )

    def _add(**kwargs):
        if kwargs["metric_key"] in existing_keys:
            return
        t = GrowthTarget.objects.create(business=business, created_by=actor, is_ai_proposed=True, **kwargs)
        existing_keys.add(t.metric_key)
        created.append(t)

    gm = ctx["gemini"]
    if gm["has_data"]:
        if gm["mention_rate"] is not None and gm["mention_rate"] < 85:
            goal = min(100.0, round(gm["mention_rate"] + 15.0, 1))
            _add(
                title="Increase business mentions in Gemini answers",
                data_source=DATA_SOURCE_GEMINI,
                metric_key="gemini_mention_rate",
                baseline_value=gm["mention_rate"],
                baseline_label=f"{gm['mention_rate']:.1f}% ({gm['mention_num']}/{gm['mention_den']} valid answers)",
                target_value=goal,
                target_label=f"{goal:.1f}%",
                measurement_period_days=30,
                priority=PRIORITY_HIGH,
                explanation=(
                    f"In Run #{gm['run_id']}, {business.name} was mentioned in {gm['mention_rate']:.1f}% of valid Gemini answers. "
                    "Expanding clear service and FAQ pages directly answering missed questions may improve coverage."
                ),
                supporting_evidence={"run_id": gm["run_id"], "missed_count": len(gm["missed_questions"])},
            )
        if gm["recommendation_rate"] is not None and gm["recommendation_rate"] < 75:
            goal = min(100.0, round(gm["recommendation_rate"] + 15.0, 1))
            _add(
                title="Improve positive recommendation coverage in Gemini",
                data_source=DATA_SOURCE_GEMINI,
                metric_key="gemini_recommendation_rate",
                baseline_value=gm["recommendation_rate"],
                baseline_label=f"{gm['recommendation_rate']:.1f}% ({gm['recommendation_num']}/{gm['recommendation_den']})",
                target_value=goal,
                target_label=f"{goal:.1f}%",
                measurement_period_days=60,
                priority=PRIORITY_MEDIUM,
                explanation="Highlight credentials, customer outcomes, and core differentiators to move neutral mentions toward positive recommendations.",
                supporting_evidence={"run_id": gm["run_id"]},
            )
        if gm["citation_rate"] is not None and gm["citation_rate"] < 60:
            goal = min(100.0, round(gm["citation_rate"] + 15.0, 1))
            _add(
                title="Improve explicit website citation coverage",
                data_source=DATA_SOURCE_GEMINI,
                metric_key="gemini_citation_rate",
                baseline_value=gm["citation_rate"],
                baseline_label=f"{gm['citation_rate']:.1f}% ({gm['citation_num']}/{gm['citation_den']} searchable answers)",
                target_value=goal,
                target_label=f"{goal:.1f}%",
                measurement_period_days=60,
                priority=PRIORITY_HIGH,
                explanation="Publish structured, authoritative service details and FAQs on your website so Gemini can cite your domain directly.",
                supporting_evidence={"run_id": gm["run_id"], "explicit_customer_citations": gm["explicit_customer_citations"]},
            )

    org = ctx["gsc_organic"]
    if org["has_data"]:
        if org["high_imp_low_ctr_pages"]:
            pg = org["high_imp_low_ctr_pages"][0]
            goal_ctr = round(min(12.0, pg["ctr"] + 2.0), 1)
            _add(
                title="Increase Search Console CTR for high-impression page",
                data_source=DATA_SOURCE_GSC_ORGANIC,
                metric_key=f"gsc_page_ctr:{pg['dimension_value'][:45]}",
                baseline_value=pg["ctr"],
                baseline_label=f"{pg['ctr']:.1f}% CTR ({pg['impressions']} impr., {pg['clicks']} clicks)",
                target_value=goal_ctr,
                target_label=f"{goal_ctr:.1f}% CTR",
                measurement_period_days=30,
                priority=PRIORITY_HIGH,
                explanation=f"Page {pg['dimension_value']} receives visibility but low click-through. Improving title and meta description may lift CTR.",
                supporting_evidence=pg,
            )
        if org["impressions"] > 0:
            goal_imp = int(round(org["impressions"] * 1.2))
            _add(
                title="Grow organic Search Console impressions for service pages",
                data_source=DATA_SOURCE_GSC_ORGANIC,
                metric_key="gsc_organic_impressions",
                baseline_value=float(org["impressions"]),
                baseline_label=f"{org['impressions']} impressions ({org['data_start_date']} to {org['data_end_date']})",
                target_value=float(goal_imp),
                target_label=f"{goal_imp} impressions",
                measurement_period_days=60,
                priority=PRIORITY_MEDIUM,
                explanation="Expanding location-specific service pages and customer FAQs can increase organic search discovery.",
                supporting_evidence={"clicks": org["clicks"], "ctr": org["ctr"]},
            )

    gai = ctx["gsc_genai"]
    if gai["has_data"]:
        goal_gai = int(max(gai["impressions"] + 20, round(gai["impressions"] * 1.25)))
        _add(
            title="Improve Google AI Overview / AI Mode impressions",
            data_source=DATA_SOURCE_GSC_GENAI,
            metric_key="gsc_genai_impressions",
            baseline_value=float(gai["impressions"]),
            baseline_label=f"{gai['impressions']} AI Search impressions ({gai['clicks']} clicks)",
            target_value=float(goal_gai),
            target_label=f"{goal_gai} impressions",
            measurement_period_days=60,
            priority=PRIORITY_MEDIUM,
            explanation="Clear, well-structured answers and FAQ schema support inclusion in Google Search AI Overviews and AI Mode (separate from standalone Gemini monitoring).",
            supporting_evidence={"clicks": gai["clicks"], "ctr": gai["ctr"]},
        )

    gbp = ctx["gbp"]
    if gbp["connected"]:
        if gbp["completeness_score"] is not None and gbp["completeness_score"] < 100:
            _add(
                title="Complete Google Business Profile information",
                data_source=DATA_SOURCE_GBP,
                metric_key="gbp_completeness_score",
                baseline_value=gbp["completeness_score"],
                baseline_label=f"{gbp['completeness_score']:.0f}% complete",
                target_value=100.0,
                target_label="100% complete",
                measurement_period_days=30,
                priority=PRIORITY_HIGH,
                explanation=f"Missing profile items: {', '.join(gbp['missing_fields']) or 'None'}. Keeping profile details accurate helps local customers find and trust you.",
                supporting_evidence={"missing_fields": gbp["missing_fields"]},
            )
        if gbp["website_clicks"] is not None:
            goal_wc = int(max(gbp["website_clicks"] + 10, round(gbp["website_clicks"] * 1.2)))
            _add(
                title="Improve Business Profile website clicks",
                data_source=DATA_SOURCE_GBP,
                metric_key="gbp_website_clicks",
                baseline_value=float(gbp["website_clicks"]),
                baseline_label=f"{gbp['website_clicks']} website clicks",
                target_value=float(goal_wc),
                target_label=f"{goal_wc} website clicks",
                measurement_period_days=30,
                priority=PRIORITY_MEDIUM,
                explanation="Stronger profile details, accurate website link, and relevant service listings can encourage more profile visitors to click through.",
                supporting_evidence={"search_impressions": gbp["search_impressions"], "maps_impressions": gbp["maps_impressions"]},
            )

    return created
