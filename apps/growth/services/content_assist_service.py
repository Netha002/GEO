"""AI-assisted, editable content & checklist draft generator for GrowthTasks.

NEVER automatically publishes to a customer's website or edits Google Business Profile.
"""
from __future__ import annotations

import json

from apps.growth.models import TaskContentDraft
from apps.growth.services.ai_engine import call_gemini_with_context
from apps.growth.services.context_builder import build_business_growth_context
from apps.subscriptions.models import ProviderCreditRate


def _build_local_draft(task, draft_type: str, ctx: dict) -> tuple[str, str]:
    biz = ctx["business"]
    svc = biz["services"][0] if biz["services"] else biz["category"]
    svcs_str = ", ".join(biz["services"]) if biz["services"] else biz["category"]
    city = biz["city"] or biz["location"]

    if draft_type == TaskContentDraft.TYPE_FAQ:
        title = f"Customer FAQ Draft — {biz['name']}"
        missed = ctx["gemini"].get("missed_questions") or []
        qs = [m["question"] for m in missed[:3]] or [
            f"What {biz['category'].lower()} services does {biz['name']} offer in {city}?",
            f"How do I book a consultation for {svc} at {biz['name']}?",
            f"Where is {biz['name']} located and how can I contact the team?",
        ]
        blocks = [f"### Frequently Asked Questions: {biz['name']} ({city})\n"]
        for i, q in enumerate(qs, 1):
            blocks.append(f"**Q{i}. {q}**\n[Edit with specific verified facts, credentials, turnaround times, and pricing guidance for {biz['name']}.]\n")
        return title, "\n".join(blocks)

    if draft_type == TaskContentDraft.TYPE_META_TAGS:
        title = f"Meta Title & Description Draft — {svc}"
        target_url = task.target_page_url or biz["website_url"]
        body = (
            f"Target URL: {target_url}\n\n"
            f"Recommended Title (<=60 chars):\n{svc} in {city} | {biz['name']}\n\n"
            f"Recommended Meta Description (<=155 chars):\n"
            f"Looking for trusted {svc.lower()} in {city}? Explore {biz['name']} for {svcs_str[:60]}. Contact us today to learn more.\n\n"
            "Review and edit before updating your website CMS."
        )
        return title, body

    if draft_type == TaskContentDraft.TYPE_STRUCTURED_DATA:
        title = f"JSON-LD Structured Data Suggestion — {biz['name']}"
        ld = {
            "@context": "https://schema.org",
            "@type": "LocalBusiness",
            "name": biz["name"],
            "url": biz["website_url"],
            "email": biz["contact_email"],
            "description": biz["description"] or f"{biz['category']} serving {biz['location']}.",
            "address": {
                "@type": "PostalAddress",
                "addressLocality": biz["city"],
                "addressRegion": biz["state"],
                "addressCountry": biz["country"],
            },
            "areaServed": biz["location"],
            "knowsAbout": biz["services"][:8],
        }
        return title, f"<!-- Review and validate in Google Rich Results Test before deploying -->\n<script type=\"application/ld+json\">\n{json.dumps(ld, indent=2)}\n</script>"

    if draft_type == TaskContentDraft.TYPE_ARTICLE_OUTLINE:
        title = f"Article Outline — Choosing {biz['category']} in {city}"
        body = (
            f"Title Idea: How to Choose the Right {biz['category']} in {city}\n\n"
            "1. Introduction: What local customers look for today\n"
            f"2. Core Services to Compare ({svcs_str})\n"
            "3. Credentials, Reviews & Transparency Checklist\n"
            f"4. Questions to Ask Before Booking in {city}\n"
            f"5. About {biz['name']} & Contact Details ({biz['website_url']})\n"
        )
        return title, body

    if draft_type == TaskContentDraft.TYPE_GBP_CHECKLIST:
        title = f"Google Business Profile Checklist — {biz['name']}"
        missing = ctx["gbp"].get("missing_fields") or []
        lines = [
            f"Manual Review Checklist for {biz['name']} (this platform is read-only and never edits your profile):",
            "- [ ] Verify primary business name matches official signage and website",
            "- [ ] Confirm primary & additional categories reflect actual services",
            f"- [ ] Confirm website URL points to {biz['website_url']}",
            "- [ ] Confirm phone number, address, and service area accuracy",
            "- [ ] Keep regular and holiday hours updated",
            "- [ ] Review service list and description for clarity",
        ]
        if missing:
            lines.append("\nMissing items flagged by last GBP sync:")
            for m in missing:
                lines.append(f"- [ ] Add missing field: {m}")
        return title, "\n".join(lines)

    if draft_type == TaskContentDraft.TYPE_CONSISTENCY_CHECK:
        title = f"Business Information Consistency Check — {biz['name']}"
        cons = ctx["gbp"].get("consistency") or {}
        if not cons.get("available"):
            return (
                title,
                "Google Business Profile is not currently connected, so live field comparison is unavailable.\n\n"
                f"Portal Reference Details:\n- Name: {biz['name']}\n- Website: {biz['website_url']}\n"
                f"- Location: {biz['location']}\n- Email: {biz['contact_email']}\n\n"
                "Manually verify these match your Google Business Profile, website footer, and major directories.",
            )
        lines = ["Comparison: GEO Platform Business Profile vs Google Business Profile (read-only sync):"]
        if cons.get("matches"):
            lines.append("\nMatching fields:")
            for m in cons["matches"]:
                lines.append(f"- [OK] {m}")
        if cons.get("issues"):
            lines.append("\nDifferences to review manually:")
            for iss in cons["issues"]:
                lines.append(f"- [REVIEW] {iss}")
        return title, "\n".join(lines)

    if draft_type == TaskContentDraft.TYPE_PAGE_IMPROVEMENT:
        title = f"Website Page Improvement Suggestions — {task.target_page_url or biz['normalized_domain']}"
        body = (
            f"Target Page: {task.target_page_url or biz['website_url']}\n\n"
            "Suggested Manual Improvements:\n"
            f"1. State clearly above the fold what {biz['name']} offers in {city}.\n"
            f"2. Highlight key services: {svcs_str}.\n"
            "3. Add concise FAQ answers matching real customer search questions.\n"
            "4. Include clear contact details, location info, and trust signals (credentials/reviews).\n"
            "5. Ensure page title and meta description align tightly with search intent."
        )
        return title, body

    # Default: service_page
    title = f"Service Page Content Draft — {svc}"
    body = (
        f"# {svc} in {city} — {biz['name']}\n\n"
        f"## Overview\n{biz['name']} provides {svc.lower()} services for customers across {biz['location']}. "
        f"{biz['description'] or '[Add verified business background and unique strengths.]'}\n\n"
        f"## Services Covered\n" + "\n".join(f"- {s}" for s in (biz["services"] or [biz["category"]])) + "\n\n"
        f"## Why Choose {biz['name']}\n- [Add verified credentials, experience, and customer outcomes]\n- Clear communication and local support in {city}\n\n"
        f"## Contact\nWebsite: {biz['website_url']} | Email: {biz['contact_email']}"
    )
    return title, body


def generate_task_content_draft(task, draft_type: str, actor) -> TaskContentDraft:
    """Create an editable TaskContentDraft (uses Gemini in live mode when enabled; otherwise structured template)."""
    valid_types = {c[0] for c in TaskContentDraft.TYPE_CHOICES}
    eff_type = draft_type if draft_type in valid_types else TaskContentDraft.TYPE_SERVICE_PAGE
    ctx = build_business_growth_context(task.business)
    title, local_body = _build_local_draft(task, eff_type, ctx)

    ai_text, provider_label, _, _ = call_gemini_with_context(
        business=task.business,
        actor=actor,
        system_instruction=(
            "Draft clear, factual, editable business content or checklist strictly from the provided business data. "
            "Do NOT invent certifications, statistics, or guarantees. Never claim content will be auto-published."
        ),
        user_prompt=f"Create a {eff_type} draft for task: {task.title}. Details: {task.description}",
        context_data=ctx,
        operation_type=ProviderCreditRate.OP_CONTENT_ASSIST,
    )
    return TaskContentDraft.objects.create(
        task=task,
        business=task.business,
        created_by=actor,
        draft_type=eff_type,
        title=title,
        content=ai_text if ai_text else local_body,
        generated_via=provider_label,
        is_approved_by_customer=False,
    )
