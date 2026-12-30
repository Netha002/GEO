"""Personalised 30-day and 90-day improvement roadmap generator across all 4 evidence categories."""
from __future__ import annotations

from apps.growth.models import (
    DATA_SOURCE_GBP,
    DATA_SOURCE_GEMINI,
    DATA_SOURCE_GSC_GENAI,
    DATA_SOURCE_GSC_ORGANIC,
    PRIORITY_HIGH,
    PRIORITY_LOW,
    PRIORITY_MEDIUM,
    GrowthRoadmap,
    GrowthTask,
)
from apps.growth.services.context_builder import build_business_growth_context


def generate_roadmap(business, actor, *, horizon_days: int = 30) -> GrowthRoadmap:
    """Generate an evidence-backed 30-day or 90-day GrowthRoadmap with suggested GrowthTasks."""
    horizon = 90 if int(horizon_days) == 90 else 30
    ctx = build_business_growth_context(business)
    biz = ctx["business"]
    gm = ctx["gemini"]
    org = ctx["gsc_organic"]
    gai = ctx["gsc_genai"]
    gbp = ctx["gbp"]

    roadmap = GrowthRoadmap.objects.create(
        business=business,
        created_by=actor,
        horizon_days=horizon,
        title=f"{horizon}-Day GEO Growth Roadmap — {business.name}",
        summary=(
            f"Personalised {horizon}-day action plan built from stored evidence across: "
            + ", ".join(ctx["sources_available"])
            + ". Review and accept tasks to move them into your execution checklist."
        ),
        sources_included=ctx["sources_available"],
        generated_via="evidence_local",
    )

    def _task(**kwargs):
        return GrowthTask.objects.create(
            business=business,
            roadmap=roadmap,
            created_by=actor,
            status=GrowthTask.STATUS_SUGGESTED,
            **kwargs,
        )

    # 1. Website recommendations (Days 1-30)
    svc_label = biz["services"][0] if biz["services"] else biz["category"]
    _task(
        title=f"Strengthen primary service page for {svc_label} in {biz['city']}",
        description=(
            f"Ensure your website ({biz['normalized_domain']}) clearly explains {svc_label}, pricing/process overview, "
            f"credentials, contact details ({biz['contact_email']}), and local service coverage in {biz['location']}."
        ),
        category=GrowthTask.CAT_WEBSITE,
        data_source=DATA_SOURCE_GEMINI if gm["has_data"] else DATA_SOURCE_GSC_ORGANIC,
        priority=PRIORITY_HIGH,
        horizon_phase=GrowthTask.PHASE_1,
        target_page_url=biz["website_url"],
        supporting_evidence={"services": biz["services"][:5], "domain": biz["normalized_domain"]},
    )
    _task(
        title="Add customer FAQ section and structured data (JSON-LD)",
        description=(
            "Publish clear Q&A content answering common customer questions and add LocalBusiness / Service / FAQPage "
            "structured data to help both search engines and AI systems parse your business details."
        ),
        category=GrowthTask.CAT_WEBSITE,
        data_source=DATA_SOURCE_GEMINI,
        priority=PRIORITY_MEDIUM,
        horizon_phase=GrowthTask.PHASE_1 if horizon == 30 else GrowthTask.PHASE_2,
        target_page_url=biz["website_url"],
        supporting_evidence={"category": biz["category"], "city": biz["city"]},
    )

    # 2. Google Search Console recommendations
    if org["high_imp_low_ctr_pages"]:
        pg = org["high_imp_low_ctr_pages"][0]
        _task(
            title="Improve title & meta description on high-impression, low-CTR page",
            description=(
                f"Page `{pg['dimension_value']}` has {pg['impressions']} organic impressions but only {pg['ctr']:.1f}% CTR "
                f"({pg['clicks']} clicks). Rewrite the title and meta description to better match user intent."
            ),
            category=GrowthTask.CAT_GSC,
            data_source=DATA_SOURCE_GSC_ORGANIC,
            priority=PRIORITY_HIGH,
            horizon_phase=GrowthTask.PHASE_1,
            target_page_url=pg["dimension_value"],
            supporting_evidence=pg,
        )
    elif org["has_data"]:
        _task(
            title="Review top organic queries for content expansion",
            description=(
                f"Analyze your {len(org['top_queries'])} top Search Console queries ({org['impressions']} total impressions) "
                "and expand service sub-sections matching high-demand queries."
            ),
            category=GrowthTask.CAT_GSC,
            data_source=DATA_SOURCE_GSC_ORGANIC,
            priority=PRIORITY_MEDIUM,
            horizon_phase=GrowthTask.PHASE_1,
            supporting_evidence={"top_queries": org["top_queries"][:5]},
        )

    if gai["has_data"]:
        _task(
            title="Optimize linked pages for Google AI Overviews & AI Mode",
            description=(
                f"Your site recorded {gai['impressions']} impressions and {gai['clicks']} clicks in Google Search AI features. "
                "Add concise summary answers, factual tables, and clear headings to pages already receiving AI impressions."
            ),
            category=GrowthTask.CAT_GSC,
            data_source=DATA_SOURCE_GSC_GENAI,
            priority=PRIORITY_MEDIUM,
            horizon_phase=GrowthTask.PHASE_2 if horizon == 90 else GrowthTask.PHASE_1,
            target_page_url=gai["top_pages"][0]["dimension_value"] if gai["top_pages"] else biz["website_url"],
            supporting_evidence={"genai_impressions": gai["impressions"], "genai_clicks": gai["clicks"]},
        )

    # 3. Google Business Profile recommendations
    if gbp["connected"]:
        if gbp["missing_fields"]:
            _task(
                title="Complete missing Google Business Profile information",
                description=(
                    f"Your profile is {gbp['completeness_score'] or 0:.0f}% complete. Review and update manually in Google Business Profile: "
                    + ", ".join(gbp["missing_fields"])
                    + ". (This platform is read-only and never modifies your profile.)"
                ),
                category=GrowthTask.CAT_GBP,
                data_source=DATA_SOURCE_GBP,
                priority=PRIORITY_HIGH,
                horizon_phase=GrowthTask.PHASE_1,
                supporting_evidence={"missing_fields": gbp["missing_fields"], "completeness_score": gbp["completeness_score"]},
            )
        if gbp["consistency"]["issues"]:
            _task(
                title="Resolve business info consistency differences",
                description="Review discrepancies between your portal profile and Google Business Profile: " + " | ".join(gbp["consistency"]["issues"]),
                category=GrowthTask.CAT_GBP,
                data_source=DATA_SOURCE_GBP,
                priority=PRIORITY_MEDIUM,
                horizon_phase=GrowthTask.PHASE_1,
                supporting_evidence={"issues": gbp["consistency"]["issues"]},
            )
        _task(
            title="Review Google Business Profile categories & local interaction trends",
            description=(
                f"Current primary category: '{gbp['primary_category'] or 'Not set'}'. "
                "Verify primary and additional categories accurately describe your core services and monitor website/call clicks monthly."
            ),
            category=GrowthTask.CAT_GBP,
            data_source=DATA_SOURCE_GBP,
            priority=PRIORITY_LOW,
            horizon_phase=GrowthTask.PHASE_2 if horizon == 90 else GrowthTask.PHASE_1,
            supporting_evidence={"primary_category": gbp["primary_category"], "website_clicks": gbp["website_clicks"]},
        )
    elif horizon == 90:
        _task(
            title="Verify Google Business Profile details & connect when approved",
            description=(
                "Ensure your Google Business Profile has verified ownership, accurate categories, hours, phone, "
                "and website URL matching your portal profile."
            ),
            category=GrowthTask.CAT_GBP,
            data_source=DATA_SOURCE_GBP,
            priority=PRIORITY_LOW,
            horizon_phase=GrowthTask.PHASE_2,
            supporting_evidence={"gbp_connected": False},
        )

    # 4. Gemini GEO recommendations
    if gm["has_data"] and gm["missed_questions"]:
        q_item = gm["missed_questions"][0]
        _task(
            title="Create content answering missed Gemini benchmark question",
            description=(
                f"In Run #{gm['run_id']}, Gemini did not mention {business.name} for: \"{q_item['question']}\". "
                f"Competitors seen: {', '.join(q_item['competitors']) or 'N/A'}. Draft a helpful page or FAQ addressing this exact topic."
            ),
            category=GrowthTask.CAT_GEMINI,
            data_source=DATA_SOURCE_GEMINI,
            priority=PRIORITY_HIGH,
            horizon_phase=GrowthTask.PHASE_1,
            linked_prompt_ids=[q_item["prompt_id"]] if q_item.get("prompt_id") else [],
            supporting_evidence=q_item,
        )
    if gm["has_data"] and gm["top_external_sources"]:
        domains = [s["domain"] for s in gm["top_external_sources"][:4]]
        _task(
            title="Audit reputable external sources & directories cited by Gemini",
            description=(
                f"Gemini frequently cited: {', '.join(domains)}. Review whether {business.name} has an accurate, "
                "complete listing or editorial presence on relevant reputable sources."
            ),
            category=GrowthTask.CAT_GEMINI,
            data_source=DATA_SOURCE_GEMINI,
            priority=PRIORITY_MEDIUM,
            horizon_phase=GrowthTask.PHASE_2 if horizon == 90 else GrowthTask.PHASE_1,
            supporting_evidence={"top_external_sources": gm["top_external_sources"][:4]},
        )

    if horizon == 90:
        _task(
            title="Quarter-end visibility review & content refresh cycle",
            description=(
                "Re-run benchmark monitoring, compare before-and-after results for completed tasks across Gemini, "
                "Search Console, and Business Profile, and refine next quarter's targets."
            ),
            category=GrowthTask.CAT_GEMINI,
            data_source=DATA_SOURCE_GEMINI,
            priority=PRIORITY_MEDIUM,
            horizon_phase=GrowthTask.PHASE_3,
            supporting_evidence={"horizon_days": 90},
        )

    return roadmap
