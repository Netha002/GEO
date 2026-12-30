"""Gemini-first AI helper for GEO Growth Assistant & Content Assistance.

- Checks active subscription entitlement before calling live Gemini.
- Uses stored evidence first; avoids unnecessary external API calls.
- Respects Admin provider activation (`is_provider_admin_enabled("gemini")`); OpenAI stays disabled.
- Logs internal API usage via `record_non_monitoring_ai_usage`.
- Deducts AI Answer Credits ONLY if an active commercial rate exists for the specific growth operation.
- Re-raises `InsufficientCreditsError` so the caller informs the customer cleanly.
- Performs bounded 1-retry on transient timeout/429/503 errors before falling back to local evidence.
- Never fabricates metrics or falls back silently to fake AI responses.
"""
from __future__ import annotations

import json
import logging
import os
import time
from decimal import Decimal
from typing import Optional

from django.conf import settings

from apps.accounts.plans import get_plan_limits
from apps.monitoring.services.provider_availability import is_provider_admin_enabled
from apps.subscriptions.credit_services import (
    InsufficientCreditsError,
    check_single_operation_credit_available,
    consume_single_operation_credit,
    record_non_monitoring_ai_usage,
)
from config.logging_utils import redact_secrets

logger = logging.getLogger(__name__)


def _live_gemini_ready(business=None) -> tuple[bool, str, str]:
    mode = (getattr(settings, "AI_PROVIDER_MODE", None) or os.getenv("AI_PROVIDER_MODE", "mock")).strip().lower()
    if mode != "live":
        return False, "", ""
    if not is_provider_admin_enabled("gemini"):
        return False, "", ""
    if business is not None:
        limits = get_plan_limits(business.owner, business=business)
        if not limits.has_active_subscription:
            return False, "", ""
    api_key = (os.getenv("GEMINI_API_KEY", "") or getattr(settings, "GEMINI_API_KEY", "") or "").strip()
    if not api_key:
        return False, "", ""
    model = (os.getenv("GEMINI_MODEL", "") or getattr(settings, "GEMINI_MODEL", "gemini-2.5-flash") or "").strip()
    return True, api_key, model


def _is_transient_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if isinstance(code, int) and code in {429, 500, 502, 503, 504}:
        return True
    msg = str(exc).lower()
    return any(tok in msg for tok in ("timeout", "timed out", "deadline", "429", "503", "unavailable", "resource_exhausted"))


def call_gemini_with_context(
    *,
    business,
    actor,
    system_instruction: str,
    user_prompt: str,
    context_data: dict,
    operation_type: str,
) -> tuple[Optional[str], str, bool, Decimal]:
    """Optionally call Google Gemini in live mode using strictly provided evidence context.

    Returns `(text_or_none, provider_label, used_external_ai, credits_charged)`.
    Raises `InsufficientCreditsError` when a commercial credit rate applies and balance is insufficient.
    """
    ready, api_key, model = _live_gemini_ready(business=business)
    if not ready:
        return None, "evidence_local", False, Decimal("0.00")

    # Pre-check credit availability BEFORE any paid external Gemini API call!
    check_single_operation_credit_available(
        business=business,
        provider="gemini",
        model=model,
        operation_type=operation_type,
        effective_mode="live",
    )

    try:
        from google import genai
        from google.genai import types
        from integrations.base_provider import UsageInfo
    except ImportError:
        return None, "evidence_local", False, Decimal("0.00")

    base_url = (getattr(settings, "GEMINI_BASE_URL", "") or os.getenv("GEMINI_BASE_URL", "")).strip()
    http_opts = types.HttpOptions(timeout=45000, base_url=base_url) if base_url else types.HttpOptions(timeout=45000)
    client = genai.Client(api_key=api_key, http_options=http_opts)

    compact_ctx = json.dumps(context_data, indent=2, default=str)[:12000]
    full_prompt = (
        f"{system_instruction}\n\n"
        f"VERIFIED STORED BUSINESS DATA (do NOT invent any metric not present here):\n{compact_ctx}\n\n"
        f"USER REQUEST:\n{user_prompt}"
    )

    last_exc: Optional[Exception] = None
    t0 = time.monotonic()
    for attempt in range(2):  # Initial attempt + max 1 bounded retry for transient failures
        try:
            resp = client.models.generate_content(
                model=model,
                contents=full_prompt,
                config=types.GenerateContentConfig(temperature=0.3),
            )
            latency_ms = int((time.monotonic() - t0) * 1000)
            text = (getattr(resp, "text", "") or "").strip()
            if not text:
                return None, "evidence_local", False, Decimal("0.00")

            meta = getattr(resp, "usage_metadata", None)
            usage_info = None
            if meta is not None:
                usage_info = UsageInfo(
                    input_tokens=getattr(meta, "prompt_token_count", None),
                    output_tokens=getattr(meta, "candidates_token_count", None),
                    cached_input_tokens=getattr(meta, "cached_content_token_count", None),
                    reasoning_tokens=getattr(meta, "thoughts_token_count", None),
                    total_tokens=getattr(meta, "total_token_count", None),
                    search_calls=0,
                )
            used_model = getattr(resp, "model_version", None) or model
            # Always record internal provider usage first so spend is never lost if concurrent credit exhaustion occurs.
            record_non_monitoring_ai_usage(
                business=business,
                platform="gemini",
                model=used_model,
                operation_type=operation_type,
                status="success",
                usage_info=usage_info,
                latency_ms=latency_ms,
                is_mock=False,
            )
            credits_charged = consume_single_operation_credit(
                business=business,
                provider="gemini",
                model=used_model,
                operation_type=operation_type,
                actor=actor,
                reason=f"GEO Growth {operation_type} for {business.name}.",
                effective_mode="live",
            )
            return text, "gemini", True, credits_charged
        except InsufficientCreditsError:
            raise
        except Exception as exc:
            last_exc = exc
            if attempt == 0 and _is_transient_error(exc):
                logger.info(
                    "Transient Gemini error during Growth %s (retrying once): %s",
                    operation_type,
                    redact_secrets(str(exc)),
                )
                time.sleep(0.5)
                continue
            break

    latency_ms = int((time.monotonic() - t0) * 1000)
    logger.warning(
        "Gemini Growth %s call failed (falling back to local evidence): %s",
        operation_type,
        redact_secrets(str(last_exc)),
    )
    try:
        record_non_monitoring_ai_usage(
            business=business,
            platform="gemini",
            model=model,
            operation_type=operation_type,
            status="failed",
            usage_info=None,
            latency_ms=latency_ms,
            is_mock=False,
            error_summary=redact_secrets(str(last_exc))[:400],
        )
    except Exception:
        pass
    return None, "evidence_local", False, Decimal("0.00")
