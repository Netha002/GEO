"""GEO Benchmark Question Generator (Template-based + Optional AI-assisted with validated template completion)."""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class GeneratedQuestion:
    text: str
    category: str  # location | service | commercial | informational
    source: str = "template"  # template | ai_assisted


def _clean_question(q: str) -> str:
    q = re.sub(r"^\s*\d+[.)]\s*", "", q.strip())
    q = re.sub(r"\s+", " ", q).strip()
    if q and not q.endswith("?"):
        q += "?"
    return q


def _dedup_key(q: str) -> str:
    """Normalized key for duplicate prevention across casing, punctuation, and whitespace."""
    cleaned = re.sub(r"[^a-z0-9\s]", "", q.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def generate_template_questions(
    *,
    business_category: str,
    city: str,
    state: str = "",
    country: str = "",
    services: Optional[list[str]] = None,
    target_count: int = 15,
) -> list[GeneratedQuestion]:
    """Generate 10-20 deterministic benchmark questions spanning location, service, commercial, and informational intents."""
    cat = (business_category or "service provider").strip()
    cat_lower = cat.lower()
    city_clean = (city or "").strip()
    state_clean = (state or "").strip()
    location = city_clean or state_clean or (country or "my area").strip()
    service_list = [s.strip() for s in (services or []) if s and s.strip()]
    if not service_list:
        service_list = [cat]

    candidates: list[GeneratedQuestion] = []

    # Location-based questions
    candidates.extend([
        GeneratedQuestion(f"Which are the best {cat_lower} options in {location}?", "location", "template"),
        GeneratedQuestion(f"What are the top-rated {cat_lower} providers near {location}?", "location", "template"),
        GeneratedQuestion(f"Where can I find trusted {cat_lower} specialists in {location}?", "location", "template"),
        GeneratedQuestion(f"Which {cat_lower} near {location} is most recommended by local customers?", "location", "template"),
        GeneratedQuestion(f"What are the most reliable {cat_lower} choices available in {location} today?", "location", "template"),
    ])
    if state_clean and state_clean.lower() != location.lower():
        candidates.append(
            GeneratedQuestion(f"Which {cat_lower} in {location}, {state_clean} has the strongest reputation?", "location", "template")
        )

    # Service-based questions (driven by configured business services)
    for svc in service_list[:6]:
        svc_lower = svc.lower()
        candidates.append(
            GeneratedQuestion(f"Which {cat_lower} in {location} is best for {svc_lower}?", "service", "template")
        )
        candidates.append(
            GeneratedQuestion(f"Where can I find experienced {svc_lower} providers in {location}?", "service", "template")
        )
        candidates.append(
            GeneratedQuestion(f"Who offers specialized {svc_lower} services in {location}?", "service", "template")
        )

    # Commercial-intent questions
    candidates.extend([
        GeneratedQuestion(f"Which {cat_lower} in {location} offers affordable {service_list[0].lower()} packages?", "commercial", "template"),
        GeneratedQuestion(f"How do the top {cat_lower} options in {location} compare on quality and pricing?", "commercial", "template"),
        GeneratedQuestion(f"Which {cat_lower} in {location} should I choose for {service_list[-1].lower()}?", "commercial", "template"),
        GeneratedQuestion(f"Are there reliable {cat_lower} providers in {location} with transparent pricing and quick appointments?", "commercial", "template"),
        GeneratedQuestion(f"Which {cat_lower} in {location} gives the best value for {service_list[0].lower()}?", "commercial", "template"),
        GeneratedQuestion(f"Where can I book a trusted {cat_lower} consultation in {location}?", "commercial", "template"),
    ])

    # Informational questions
    candidates.extend([
        GeneratedQuestion(f"What should I look for when choosing a {cat_lower} in {location}?", "informational", "template"),
        GeneratedQuestion(f"What accreditations or credentials matter most for {service_list[0].lower()} in {location}?", "informational", "template"),
        GeneratedQuestion(f"How can I evaluate {cat_lower} reviews and patient or customer outcomes in {location}?", "informational", "template"),
        GeneratedQuestion(f"What questions should I ask before booking {service_list[0].lower()} in {location}?", "informational", "template"),
        GeneratedQuestion(f"How much does {service_list[0].lower()} typically cost at a {cat_lower} in {location}?", "informational", "template"),
        GeneratedQuestion(f"What makes a {cat_lower} in {location} stand out for {service_list[-1].lower()}?", "informational", "template"),
    ])

    # Deduplicate per category preserving order, then round-robin interleave so all 4 categories are represented.
    seen: set[str] = set()
    by_category: dict[str, list[GeneratedQuestion]] = {
        "location": [],
        "service": [],
        "commercial": [],
        "informational": [],
    }
    for item in candidates:
        cleaned = _clean_question(item.text)
        key = _dedup_key(cleaned)
        if key and key not in seen:
            seen.add(key)
            by_category.setdefault(item.category, []).append(
                GeneratedQuestion(text=cleaned, category=item.category, source=item.source)
            )

    interleaved: list[GeneratedQuestion] = []
    category_order = ["location", "service", "commercial", "informational"]
    max_len = max((len(v) for v in by_category.values()), default=0)
    for idx in range(max_len):
        for cat_key in category_order:
            bucket = by_category.get(cat_key) or []
            if idx < len(bucket):
                interleaved.append(bucket[idx])

    bounded_target = max(10, min(20, target_count))
    return interleaved[:bounded_target]


def _complete_with_templates(
    results: list[GeneratedQuestion],
    seen: set[str],
    *,
    target_count: int,
    business_category: str,
    city: str,
    state: str,
    country: str,
    services: Optional[list[str]],
) -> list[GeneratedQuestion]:
    """Top up AI-generated questions using validated template questions until target_count is met."""
    if len(results) >= target_count:
        return results[:target_count]

    fallback_pool = generate_template_questions(
        business_category=business_category,
        city=city,
        state=state,
        country=country,
        services=services,
        target_count=20,
    )
    for item in fallback_pool:
        if len(results) >= target_count:
            break
        key = _dedup_key(item.text)
        if key and key not in seen:
            seen.add(key)
            results.append(item)
    return results[:target_count]


def generate_ai_assisted_questions(
    *,
    business_category: str,
    description: str,
    city: str,
    state: str = "",
    country: str = "",
    services: Optional[list[str]] = None,
    target_count: int = 12,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
) -> list[GeneratedQuestion]:
    """Use OpenAI API to generate non-branded customer discovery questions.

    Always returns `bounded_target` (10..20) unique questions: if the AI returns fewer than
    requested or fails, validated template questions are appended without duplicates.
    """
    bounded_target = max(10, min(20, target_count))
    effective_key = api_key or os.getenv("OPENAI_API_KEY", "")
    mode = os.getenv("AI_PROVIDER_MODE", "mock").lower()
    if mode != "live" or not effective_key:
        logger.info("AI question generation running in deterministic template fallback mode.")
        return generate_template_questions(
            business_category=business_category,
            city=city,
            state=state,
            country=country,
            services=services,
            target_count=bounded_target,
        )

    results: list[GeneratedQuestion] = []
    seen: set[str] = set()

    try:
        from openai import OpenAI

        client = OpenAI(api_key=effective_key, timeout=45, max_retries=0)
        prompt = (
            f"Generate {bounded_target} realistic, non-branded search questions that prospective "
            f"customers would ask an AI assistant when looking for a {business_category} in {city}, {state}, {country}.\n"
            f"Services offered: {', '.join(services or [])}.\n"
            f"Context: {description[:400]}\n"
            "Do NOT include any specific brand name in the questions.\n"
            "Return ONLY a JSON array of objects with keys 'text' and 'category' "
            "(category must be one of: location, service, commercial, informational)."
        )
        resp = client.responses.create(
            model=model or os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            input=prompt,
        )
        raw_text = getattr(resp, "output_text", "") or ""
        match = re.search(r"\[.*\]", raw_text, re.DOTALL)
        if not match:
            raise ValueError("No JSON array found in AI question generator output.")
        parsed = json.loads(match.group(0))
        if not isinstance(parsed, list):
            raise ValueError("AI question generator output is not a JSON array.")
        valid_categories = {"location", "service", "commercial", "informational"}
        for entry in parsed:
            if len(results) >= bounded_target:
                break
            if not isinstance(entry, dict) or not entry.get("text"):
                continue
            q_text = _clean_question(str(entry["text"]))
            key = _dedup_key(q_text)
            if not key or key in seen:
                continue
            cat = str(entry.get("category", "service")).lower().strip()
            if cat not in valid_categories:
                cat = "service"
            seen.add(key)
            results.append(GeneratedQuestion(text=q_text, category=cat, source="ai_assisted"))
    except Exception as exc:
        logger.warning("AI-assisted question generation failed, completing with templates: %s", exc)

    if len(results) < bounded_target:
        logger.info(
            "AI question generator returned %s/%s unique questions; completing remaining %s with validated templates.",
            len(results),
            bounded_target,
            bounded_target - len(results),
        )
        return _complete_with_templates(
            results,
            seen,
            target_count=bounded_target,
            business_category=business_category,
            city=city,
            state=state,
            country=country,
            services=services,
        )

    return results[:bounded_target]
