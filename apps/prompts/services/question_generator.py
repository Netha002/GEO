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


def _parse_questions_json(raw_text: str, bounded_target: int) -> list[GeneratedQuestion]:
    match = re.search(r"\[.*\]", raw_text or "", re.DOTALL)
    if not match:
        raise ValueError("No JSON array found in AI question generator output.")
    parsed = json.loads(match.group(0))
    if not isinstance(parsed, list):
        raise ValueError("AI question generator output is not a JSON array.")
    valid_categories = {"location", "service", "commercial", "informational"}
    results: list[GeneratedQuestion] = []
    seen: set[str] = set()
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
    return results


def _generate_via_gemini(prompt: str, *, api_key: str, model: str, base_url: str = ""):
    from google import genai
    from google.genai import types
    from integrations.base_provider import UsageInfo

    http_opts = types.HttpOptions(timeout=45000, base_url=base_url) if base_url else types.HttpOptions(timeout=45000)
    client = genai.Client(api_key=api_key, http_options=http_opts)
    resp = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(temperature=0.4),
    )
    raw_text = getattr(resp, "text", "") or ""
    meta = getattr(resp, "usage_metadata", None)
    usage_info = None
    if meta is not None:
        in_tok = getattr(meta, "prompt_token_count", None)
        out_tok = getattr(meta, "candidates_token_count", None)
        tot_tok = getattr(meta, "total_token_count", None)
        cached_tok = getattr(meta, "cached_content_token_count", None)
        think_tok = getattr(meta, "thoughts_token_count", None)
        usage_info = UsageInfo(
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_input_tokens=cached_tok,
            reasoning_tokens=think_tok,
            total_tokens=tot_tok,
            search_calls=0,
        )
    used_model = getattr(resp, "model_version", None) or model
    return raw_text, usage_info, used_model


def generate_ai_assisted_questions(
    *,
    business_category: str,
    description: str,
    city: str,
    state: str = "",
    country: str = "",
    services: Optional[list[str]] = None,
    target_count: int = 12,
    business_name: str = "",
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    usage_callback=None,
    allowed_providers: Optional[list[str]] = None,
) -> list[GeneratedQuestion]:
    """Use an enabled AI provider (Gemini preferred when OpenAI disabled) to generate non-branded questions.

    Always returns `bounded_target` (10..20) unique questions: if no provider is enabled/live or
    the call returns fewer than requested, validated template questions complete the list cleanly.
    """
    bounded_target = max(10, min(20, target_count))
    mode = os.getenv("AI_PROVIDER_MODE", "mock").lower()
    effective_openai_key = api_key or os.getenv("OPENAI_API_KEY", "")
    effective_gemini_key = os.getenv("GEMINI_API_KEY", "")

    allow_set = {p.strip().lower() for p in allowed_providers} if allowed_providers is not None else None
    openai_ok = bool(effective_openai_key) and (allow_set is None or "openai" in allow_set)
    gemini_ok = bool(effective_gemini_key) and (allow_set is None or "gemini" in allow_set)

    # Prefer OpenAI when explicitly passed api_key or allowed & configured; otherwise use Gemini if enabled; else templates.
    chosen_provider = ""
    if api_key and openai_ok:
        chosen_provider = "openai"
    elif allow_set is not None:
        if "gemini" in allow_set and gemini_ok:
            chosen_provider = "gemini"
        elif "openai" in allow_set and openai_ok:
            chosen_provider = "openai"
    elif openai_ok:
        chosen_provider = "openai"
    elif gemini_ok:
        chosen_provider = "gemini"

    if mode != "live" or not chosen_provider:
        logger.info("AI question generation running in deterministic template fallback mode.")
        return generate_template_questions(
            business_category=business_category,
            city=city,
            state=state,
            country=country,
            services=services,
            target_count=bounded_target,
        )

    brand_exclusion = (
        f"Do NOT include the brand name '{business_name.strip()}' or any other specific brand name in the questions.\n"
        if business_name and business_name.strip()
        else "Do NOT include any specific brand name in the questions.\n"
    )
    prompt = (
        f"Generate {bounded_target} realistic, non-branded search questions that prospective "
        f"customers would ask an AI assistant when looking for a {business_category} in {city}, {state}, {country}.\n"
        f"Services offered: {', '.join(services or [])}.\n"
        f"Context: {description[:400]}\n"
        f"{brand_exclusion}"
        "Return ONLY a JSON array of objects with keys 'text' and 'category' "
        "(category must be one of: location, service, commercial, informational)."
    )

    results: list[GeneratedQuestion] = []
    seen: set[str] = set()
    used_model = (
        (model or os.getenv("OPENAI_MODEL", "gpt-4o-mini"))
        if chosen_provider == "openai"
        else (model or os.getenv("GEMINI_MODEL", "gemini-2.5-flash"))
    )
    usage_logged = False
    import time as _time
    from integrations.base_provider import UsageInfo
    t0 = _time.monotonic()

    try:
        if chosen_provider == "gemini":
            gm_base = (base_url if base_url is not None else os.getenv("GEMINI_BASE_URL", "")).strip()
            raw_text, usage_info, resp_model = _generate_via_gemini(
                prompt,
                api_key=effective_gemini_key,
                model=used_model,
                base_url=gm_base,
            )
        else:
            from openai import OpenAI

            client_kwargs = {"api_key": effective_openai_key, "timeout": 45, "max_retries": 0}
            effective_base_url = (base_url if base_url is not None else os.getenv("OPENAI_BASE_URL", "")).strip()
            if effective_base_url:
                client_kwargs["base_url"] = effective_base_url
            client = OpenAI(**client_kwargs)
            resp = client.responses.create(
                model=used_model,
                input=prompt,
            )
            usage_obj = getattr(resp, "usage", None)
            usage_info = None
            if usage_obj is not None:
                in_tok = getattr(usage_obj, "input_tokens", None)
                out_tok = getattr(usage_obj, "output_tokens", None)
                tot_tok = getattr(usage_obj, "total_tokens", None)
                in_det = getattr(usage_obj, "input_tokens_details", None)
                out_det = getattr(usage_obj, "output_tokens_details", None)
                usage_info = UsageInfo(
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cached_input_tokens=getattr(in_det, "cached_tokens", None) if in_det else None,
                    reasoning_tokens=getattr(out_det, "reasoning_tokens", None) if out_det else None,
                    total_tokens=tot_tok,
                    search_calls=0,
                )
            resp_model = getattr(resp, "model", None) or used_model
            raw_text = getattr(resp, "output_text", "") or ""

        latency_ms = int((_time.monotonic() - t0) * 1000)
        if usage_callback is not None:
            usage_callback(
                platform=chosen_provider,
                model=resp_model,
                status="success",
                usage_info=usage_info,
                latency_ms=latency_ms,
                error_summary="",
            )
            usage_logged = True

        results = _parse_questions_json(raw_text, bounded_target)
        seen = {_dedup_key(q.text) for q in results}
    except Exception as exc:
        logger.warning("AI-assisted question generation failed (%s), completing with templates: %s", chosen_provider, exc)
        if usage_callback is not None and not usage_logged:
            usage_callback(
                platform=chosen_provider,
                model=used_model,
                status="failed",
                usage_info=None,
                latency_ms=int((_time.monotonic() - t0) * 1000),
                error_summary=str(exc)[:500],
            )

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
