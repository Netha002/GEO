"""Conversational AI GEO Growth Assistant grounded strictly in stored multi-source data."""
from __future__ import annotations

from decimal import Decimal

from apps.growth.models import GrowthAssistantMessage, GrowthAssistantThread
from apps.growth.services.ai_engine import call_gemini_with_context
from apps.growth.services.context_builder import build_business_growth_context
from apps.growth.services.progress_service import build_progress_summary
from apps.subscriptions.models import ProviderCreditRate

SYSTEM_PROMPT = (
    "You are the GEO Growth Assistant inside the GEO Intelligence Platform. "
    "Answer clearly in plain English for a business owner (avoid jargon). "
    "Use ONLY the verified stored data provided. Keep Gemini AI monitoring, "
    "Google Search Console Organic, Google Search Console AI Overviews/AI Mode, "
    "and Google Business Profile strictly separate — never merge them into a single score. "
    "Never guarantee rankings or invent missing numbers. "
    "Always mention which data source backs each insight."
)


def _fmt_pct(v) -> str:
    return f"{v:.1f}%" if v is not None else "N/A"


def _build_local_evidence_reply(question: str, ctx: dict, business) -> tuple[str, list[str]]:
    """Deterministic, zero-hallucination evidence answer using stored DB records."""
    q = (question or "").lower()
    biz = ctx["business"]
    gm = ctx["gemini"]
    org = ctx["gsc_organic"]
    gai = ctx["gsc_genai"]
    gbp = ctx["gbp"]
    sources: list[str] = []

    # 1. Progress after completed tasks
    if any(k in q for k in ("improved", "progress", "after completing", "after my tasks", "before and after")):
        prog = build_progress_summary(business)
        sources.append("progress_tracking")
        if not prog:
            return (
                f"No completed improvement tasks are recorded yet for {biz['name']}. "
                "Accept and complete tasks in My Tasks to start tracking before-and-after changes across Gemini, Search Console, and Business Profile.",
                sources,
            )
        lines = [f"Here is the before-and-after status for {len(prog)} completed task(s) on {biz['name']}:"]
        for item in prog[:5]:
            t = item["task"]
            lines.append(f"- **{t.title}** (completed {t.completed_at.strftime('%d %b %Y') if t.completed_at else 'recently'}): {item['status_summary']}")
        lines.append(
            "\nNote: Search traffic and AI-generated answers fluctuate naturally; observed changes after a task do not by themselves prove causation."
        )
        return "\n".join(lines), sources

    # 2. 30-day growth plan / what to improve this month
    if any(k in q for k in ("30-day", "30 day", "growth plan", "improve this month", "roadmap", "action plan")):
        lines = [f"Recommended 30-day GEO growth priorities for **{biz['name']}** based on your stored data:\n"]
        step = 1
        if gm["has_data"] and gm["missed_questions"]:
            sources.append("gemini_geo")
            sample = gm["missed_questions"][0]["question"]
            lines.append(
                f"{step}. **Gemini AI Monitoring:** Your business appeared in {_fmt_pct(gm['mention_rate'])} of valid answers and was absent on {len(gm['missed_questions'])} question(s) (e.g., \"{sample}\"). Create dedicated service/FAQ content directly answering these customer questions."
            )
            step += 1
        if org["has_data"] and org["high_imp_low_ctr_pages"]:
            sources.append("search_console_organic")
            pg = org["high_imp_low_ctr_pages"][0]
            lines.append(
                f"{step}. **Google Search Console (Organic):** Improve title & meta description for `{pg['dimension_value']}` ({pg['impressions']} impressions, {pg['ctr']:.1f}% CTR)."
            )
            step += 1
        if gai["has_data"]:
            sources.append("search_console_genai")
            lines.append(
                f"{step}. **Google AI Overviews & AI Mode:** Currently {gai['impressions']} impressions and {gai['clicks']} clicks (separate from standalone Gemini monitoring). Strengthen clear answers, structured data, and concise definitions on your linked pages."
            )
            step += 1
        if gbp["connected"] and gbp["missing_fields"]:
            sources.append("google_business_profile")
            lines.append(
                f"{step}. **Google Business Profile ({gbp['completeness_score'] or 0:.0f}% complete):** Complete missing fields: {', '.join(gbp['missing_fields'][:4])}."
            )
            step += 1
        if step == 1:
            lines.append(
                "Run a Gemini monitoring sweep and optionally connect Google Search Console or Google Business Profile to unlock evidence-backed 30-day priorities."
            )
        lines.append("\nYou can generate a full structured plan under **GEO Growth Center → Improvement Roadmap**.")
        return "\n".join(lines), sources or ["business_profile"]

    # 3. Competitors appearing more frequently
    if any(k in q for k in ("competitor", "rival", "other business")):
        sources.append("gemini_geo")
        if not gm["has_data"]:
            return (
                f"No Gemini monitoring results are stored yet for {biz['name']}. Run a monitoring sweep to compare your mention rate with tracked competitors.",
                sources,
            )
        comps = sorted(
            gm["competitor_metrics"].items(),
            key=lambda kv: (kv[1]["mention_rate"]["rate"] or 0),
            reverse=True,
        )
        lines = [
            f"From your latest Gemini monitoring run (#{gm['run_id']}, {gm['run_date']}), **{biz['name']}** had a Mention Rate of **{_fmt_pct(gm['mention_rate'])}** and Share of Voice of **{_fmt_pct(gm['share_of_voice'])}**."
        ]
        if comps:
            lines.append("\nTop tracked competitors:")
            for name, stats in comps[:5]:
                lines.append(
                    f"- {name}: Mention {_fmt_pct(stats['mention_rate']['rate'])}, Recommendation {_fmt_pct(stats['recommendation_rate']['rate'])}"
                )
        if gm["missed_questions"]:
            lines.append(f"\nMissed questions where you did not appear ({len(gm['missed_questions'])}):")
            for m in gm["missed_questions"][:3]:
                comp_str = ", ".join(m["competitors"]) if m["competitors"] else "none listed"
                lines.append(f"- \"{m['question']}\" (competitors seen: {comp_str})")
        lines.append(
            "\nFocus on strengthening service detail pages, customer FAQs, and accurate listings on the external sources Gemini cites in those answers."
        )
        return "\n".join(lines), sources

    # 4. High impressions but fewer clicks (Search Console Organic)
    if any(k in q for k in ("impression", "fewer clicks", "low ctr", "ctr", "click")):
        sources.append("search_console_organic")
        if not org["has_data"]:
            return (
                "No Google Search Console organic data is synced for this business yet. Connect Google Search Console to analyze impressions, clicks, and low-CTR pages.",
                sources,
            )
        lines = [
            f"**Google Search Console (Organic, {org['data_start_date']} to {org['data_end_date']}):** "
            f"{org['clicks']} clicks, {org['impressions']} impressions, CTR {_fmt_pct(org['ctr'])}, avg position {org['avg_position'] if org['avg_position'] is not None else 'N/A'}."
        ]
        if org["high_imp_low_ctr_pages"]:
            lines.append("\nPages with higher impressions (≥50) but lower CTR (<3%):")
            for p in org["high_imp_low_ctr_pages"][:5]:
                lines.append(f"- `{p['dimension_value']}` — {p['impressions']} impressions, {p['clicks']} clicks ({p['ctr']:.1f}% CTR)")
            lines.append("\nImproving page titles, meta descriptions, and matching heading intent can help earn more clicks (results are not guaranteed).")
        else:
            lines.append("\nNo high-impression, low-CTR pages crossed the threshold in the current synced window.")
        return "\n".join(lines), sources

    # 5. Google AI Overviews / AI Mode performance
    if any(k in q for k in ("ai overview", "ai mode", "generative ai", "google ai")):
        sources.append("search_console_genai")
        if not gai["connected"]:
            return (
                "Google Search Console is not connected yet. Connect it to track Google Search AI Overviews and AI Mode impressions and clicks (tracked separately from standalone Gemini monitoring).",
                sources,
            )
        if not gai["has_data"]:
            return (
                f"Google Search AI Overviews & AI Mode (`scope=generativeAi`): no data returned yet. {gai.get('note', '')} "
                "Note that Google does not report search queries or average position for this scope, and this is separate from standalone Gemini app monitoring.",
                sources,
            )
        lines = [
            f"**Google Search AI Overviews & AI Mode (`scope=generativeAi`):** "
            f"{gai['impressions']} impressions, {gai['clicks']} clicks, CTR {_fmt_pct(gai['ctr'])}. "
            "(Google does not provide queries or average position for this scope, and it is separate from standalone Gemini monitoring.)"
        ]
        if gai["top_pages"]:
            lines.append("\nTop linked pages in Google AI Search features:")
            for p in gai["top_pages"][:5]:
                lines.append(f"- `{p['dimension_value']}` — {p['impressions']} impressions, {p['clicks']} clicks")
        return "\n".join(lines), sources

    # 6. Google Business Profile / Maps
    if any(k in q for k in ("business profile", "maps", "local", "gbp", "call", "direction")):
        sources.append("google_business_profile")
        if not gbp["connected"]:
            return (
                "Google Business Profile is not connected for this business yet (read-only connection becomes available once Google API approval is enabled). Once connected, you can inspect Search/Maps impressions, calls, website clicks, direction requests, and profile completeness.",
                sources,
            )
        def _val(v):
            return str(v) if v is not None else "No data returned"

        lines = [
            f"**Google Business Profile ({gbp['location_title'] or biz['name']}, {gbp['data_start_date'] or 'N/A'} to {gbp['data_end_date'] or 'N/A'}):**",
            f"- Search & Maps Impressions: {_val(gbp['total_impressions'])} (Search: {_val(gbp['search_impressions'])}, Maps: {_val(gbp['maps_impressions'])})",
            f"- Website Clicks: {_val(gbp['website_clicks'])}, Call Clicks: {_val(gbp['call_clicks'])}, Direction Requests: {_val(gbp['direction_requests'])}",
            f"- Profile Completeness: {gbp['completeness_score'] or 0:.0f}%",
        ]
        if gbp["missing_fields"]:
            lines.append(f"- Missing profile fields: {', '.join(gbp['missing_fields'])}")
        if gbp["consistency"]["issues"]:
            lines.append("\nConsistency checks to review manually in Google Business Profile:")
            for iss in gbp["consistency"]["issues"]:
                lines.append(f"- {iss}")
        return "\n".join(lines), sources

    # 7. Which pages to improve
    if any(k in q for k in ("which website page", "which page", "pages should i improve")):
        lines = [f"Pages to review first for **{biz['name']}**:"]
        if org["high_imp_low_ctr_pages"]:
            sources.append("search_console_organic")
            lines.append("\nFrom **Google Search Console (Organic)** (high impressions, low CTR):")
            for p in org["high_imp_low_ctr_pages"][:4]:
                lines.append(f"- `{p['dimension_value']}` ({p['impressions']} impr., {p['ctr']:.1f}% CTR)")
        elif org["top_pages"]:
            sources.append("search_console_organic")
            lines.append("\nTop **Google Search Console (Organic)** landing pages to strengthen with FAQs and structured data:")
            for p in org["top_pages"][:3]:
                lines.append(f"- `{p['dimension_value']}` ({p['clicks']} clicks, {p['impressions']} impr.)")
        if gai["top_pages"]:
            sources.append("search_console_genai")
            lines.append("\nLinked pages appearing in **Google AI Overviews & AI Mode**:")
            for p in gai["top_pages"][:3]:
                lines.append(f"- `{p['dimension_value']}` ({p['impressions']} impr.)")
        if gm["has_data"] and gm["missed_questions"]:
            sources.append("gemini_geo")
            lines.append(
                f"\nContent gap from **Gemini AI Monitoring**: create or expand a page answering \"{gm['missed_questions'][0]['question']}\"."
            )
        if not sources:
            sources.append("business_profile")
            lines.append(f"Start by checking your main service pages on `{biz['normalized_domain']}` for clear service descriptions, location context, FAQs, and contact details.")
        return "\n".join(lines), sources

    # 8. Default: Why not appearing in Gemini / overall multi-source snapshot
    lines = [f"Visibility snapshot for **{biz['name']}** (each data source kept separate):"]
    if gm["has_data"]:
        sources.append("gemini_geo")
        lines.append(
            f"\n- **Gemini AI Monitoring (Run #{gm['run_id']}, {gm['run_date']}):** Mention Rate {_fmt_pct(gm['mention_rate'])}, Recommendation Rate {_fmt_pct(gm['recommendation_rate'])}, Website Citation Rate {_fmt_pct(gm['citation_rate'])}, Share of Voice {_fmt_pct(gm['share_of_voice'])}."
        )
        if gm["missed_questions"]:
            lines.append(
                f"  - Your business did not appear in {len(gm['missed_questions'])} Gemini question(s), such as: \"{gm['missed_questions'][0]['question']}\"."
            )
    else:
        lines.append("\n- **Gemini AI Monitoring:** No completed monitoring run yet.")
    if org["has_data"]:
        sources.append("search_console_organic")
        lines.append(
            f"- **Google Search Console (Organic):** {org['clicks']} clicks, {org['impressions']} impressions, CTR {_fmt_pct(org['ctr'])}."
        )
    if gai["has_data"]:
        sources.append("search_console_genai")
        lines.append(
            f"- **Google AI Overviews & AI Mode:** {gai['impressions']} impressions, {gai['clicks']} clicks."
        )
    if gbp["connected"]:
        sources.append("google_business_profile")
        lines.append(
            f"- **Google Business Profile:** Completeness {gbp['completeness_score'] or 0:.0f}%, Website Clicks: {gbp['website_clicks'] if gbp['website_clicks'] is not None else 'No data returned'}."
        )
    return "\n".join(lines), sources or ["business_profile"]


def ask_growth_assistant(
    *,
    thread: GrowthAssistantThread,
    business,
    customer,
    question: str,
) -> GrowthAssistantMessage:
    """Persist user message, reuse recent identical reply (avoids redundant AI calls), or reply via Gemini/evidence."""
    from datetime import timedelta
    from django.utils import timezone

    clean_q = (question or "").strip()
    norm_q = " ".join(clean_q.lower().split())

    # Duplicate-click / rapid repeat guard: reuse an identical recent answer within 120 seconds
    cutoff = timezone.now() - timedelta(seconds=120)
    recent_msgs = list(
        thread.messages.filter(created_at__gte=cutoff).order_by("created_at", "id")
    )
    for idx in range(len(recent_msgs) - 1):
        u_msg = recent_msgs[idx]
        a_msg = recent_msgs[idx + 1]
        if (
            u_msg.role == GrowthAssistantMessage.ROLE_USER
            and a_msg.role == GrowthAssistantMessage.ROLE_ASSISTANT
            and " ".join(u_msg.content.lower().split()) == norm_q
        ):
            return a_msg

    GrowthAssistantMessage.objects.create(
        thread=thread,
        role=GrowthAssistantMessage.ROLE_USER,
        content=clean_q,
    )

    ctx = build_business_growth_context(business)
    fallback_text, used_sources = _build_local_evidence_reply(clean_q, ctx, business)

    ai_text, provider_label, used_ext, credits_charged = call_gemini_with_context(
        business=business,
        actor=customer,
        system_instruction=SYSTEM_PROMPT,
        user_prompt=clean_q,
        context_data=ctx,
        operation_type=ProviderCreditRate.OP_GROWTH_ASSISTANT,
    )
    reply_text = ai_text if ai_text else fallback_text

    msg = GrowthAssistantMessage.objects.create(
        thread=thread,
        role=GrowthAssistantMessage.ROLE_ASSISTANT,
        content=reply_text,
        context_sources_used=ctx["sources_available"] if used_ext else used_sources,
        ai_provider=GrowthAssistantMessage.PROVIDER_GEMINI if used_ext else GrowthAssistantMessage.PROVIDER_LOCAL,
        used_external_ai=used_ext,
        credits_charged=credits_charged if isinstance(credits_charged, Decimal) else Decimal("0.00"),
    )
    thread.save(update_fields=["updated_at"])
    return msg
