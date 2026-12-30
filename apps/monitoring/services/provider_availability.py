"""Centralized Admin-controlled AI provider availability & readiness checks.

API keys are NEVER stored in the database or exposed in views/logs.
Effective availability requires ALL applicable conditions:
1. Admin has enabled the provider (`AIProviderSetting.is_enabled=True`).
2. Required API credentials are configured in environment variables (required in live mode).
3. A model identifier is configured.
4. Credit rate is configured (and non-placeholder commercial in live mode).
5. Required search SDK / capability is available.
6. Platform spending controls permit execution (no emergency disable switch & within budget).
"""
from __future__ import annotations

import importlib.util
import os
from datetime import date
from decimal import Decimal
from typing import Iterable, Optional

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.accounts.plans import PlanLimitError, get_plan_limits
from apps.monitoring.models import AIProviderSetting, ProviderExecution
from apps.monitoring.services.cost_tracking import (
    _monthly_usage_aggregates,
    current_billing_period_bounds,
    get_budget_config,
)
from apps.subscriptions.credit_services import (
    CreditConfigurationError,
    resolve_credit_rate,
    resolve_provider_model,
    resolve_search_mode,
)
from apps.subscriptions.models import ProviderCreditRate

SUPPORTED_PROVIDERS = (
    ProviderExecution.PLATFORM_GEMINI,
    ProviderExecution.PLATFORM_OPENAI,
)
PROVIDER_LABELS = {
    ProviderExecution.PLATFORM_GEMINI: "Google Gemini",
    ProviderExecution.PLATFORM_OPENAI: "OpenAI",
}
PROVIDER_ENV_KEYS = {
    ProviderExecution.PLATFORM_GEMINI: "GEMINI_API_KEY",
    ProviderExecution.PLATFORM_OPENAI: "OPENAI_API_KEY",
}
INITIAL_DEFAULTS = {
    ProviderExecution.PLATFORM_GEMINI: True,
    ProviderExecution.PLATFORM_OPENAI: False,
}


class ProviderDisabledError(PlanLimitError):
    """Raised when an Admin-disabled or unready AI provider is requested."""


def _effective_mode(explicit_mode: Optional[str] = None) -> str:
    return (
        explicit_mode
        or getattr(settings, "AI_PROVIDER_MODE", None)
        or os.getenv("AI_PROVIDER_MODE", "mock")
    ).strip().lower()


def _is_env_key_configured(provider: str) -> bool:
    env_var = PROVIDER_ENV_KEYS.get(provider, "")
    if not env_var:
        return False
    val = (os.getenv(env_var, "") or getattr(settings, env_var, "") or "").strip()
    return bool(val)


def _configured_live_model(provider: str) -> str:
    if provider == ProviderExecution.PLATFORM_OPENAI:
        return (os.getenv("OPENAI_MODEL", "") or getattr(settings, "OPENAI_MODEL", "gpt-4o-mini") or "").strip()
    return (os.getenv("GEMINI_MODEL", "") or getattr(settings, "GEMINI_MODEL", "gemini-2.5-flash") or "").strip()


def _search_capability_status(provider: str) -> tuple[bool, str]:
    if provider == ProviderExecution.PLATFORM_OPENAI:
        sdk_ok = importlib.util.find_spec("openai") is not None
        req_ws = os.getenv("OPENAI_REQUIRE_WEB_SEARCH", "True").strip().lower() in {"1", "true", "yes"}
        if not sdk_ok:
            return False, "OpenAI SDK not installed"
        if req_ws:
            return True, "Web Search enabled"
        return True, "Non-search mode"
    # Gemini
    sdk_ok = importlib.util.find_spec("google.genai") is not None
    if not sdk_ok:
        return False, "google-genai SDK not installed"
    return True, "Google Search Grounding configured"


def get_provider_setting(provider: str) -> Optional[AIProviderSetting]:
    """Read-only lookup of the AIProviderSetting row (never writes during GET)."""
    p = (provider or "").strip().lower()
    if p not in SUPPORTED_PROVIDERS:
        return None
    return AIProviderSetting.objects.select_related("updated_by").filter(provider=p).first()


def is_provider_admin_enabled(provider: str) -> bool:
    """Return True if Admin has enabled `provider` (safe initial default if row missing)."""
    p = (provider or "").strip().lower()
    if p not in SUPPORTED_PROVIDERS:
        return False
    row = AIProviderSetting.objects.filter(provider=p).values_list("is_enabled", flat=True).first()
    if row is None:
        return INITIAL_DEFAULTS.get(p, False)
    return bool(row)


def get_provider_status(
    provider: str,
    *,
    effective_mode: Optional[str] = None,
    as_of_date: Optional[date] = None,
) -> dict:
    """Compute complete non-sensitive Admin & runtime readiness status for one AI provider."""
    p = (provider or "").strip().lower()
    mode = _effective_mode(effective_mode)
    ref_date = as_of_date or timezone.localdate()

    setting_row = get_provider_setting(p)
    admin_enabled = setting_row.is_enabled if setting_row is not None else INITIAL_DEFAULTS.get(p, False)
    key_configured = _is_env_key_configured(p)
    live_model = _configured_live_model(p)
    active_model = resolve_provider_model(p, effective_mode=mode)
    search_mode = resolve_search_mode(p)
    search_ok, search_label = _search_capability_status(p)

    # Check exact LIVE commercial credit rate status (for Admin readiness visibility)
    live_rate_status = "missing"
    live_rate_obj = None
    try:
        live_rate_obj = resolve_credit_rate(
            p,
            live_model,
            operation_type=ProviderCreditRate.OP_ANSWER,
            search_mode=search_mode,
            as_of_date=ref_date,
            effective_mode="live",
            allow_placeholder=False,
        )
        live_rate_status = "commercial"
    except CreditConfigurationError:
        # Check if a placeholder rate exists
        try:
            live_rate_obj = resolve_credit_rate(
                p,
                live_model,
                operation_type=ProviderCreditRate.OP_ANSWER,
                search_mode=search_mode,
                as_of_date=ref_date,
                effective_mode="mock",
                allow_placeholder=True,
            )
            live_rate_status = "placeholder" if live_rate_obj.is_placeholder else "commercial"
        except CreditConfigurationError:
            live_rate_status = "missing"

    # Check credit rate usable in the CURRENT runtime mode (live vs mock)
    runtime_rate_ok = False
    runtime_rate_error = ""
    try:
        resolve_credit_rate(
            p,
            active_model,
            operation_type=ProviderCreditRate.OP_ANSWER,
            search_mode=search_mode,
            as_of_date=ref_date,
            effective_mode=mode,
        )
        runtime_rate_ok = True
    except CreditConfigurationError as exc:
        runtime_rate_error = str(exc)

    # Check platform spending controls (emergency switch + monthly provider & combined budgets)
    cfg = get_budget_config(for_update=False)
    start, end, _ = current_billing_period_bounds(tz_name=cfg.billing_timezone)
    emergency_disabled = bool(
        cfg.openai_emergency_disabled if p == "openai" else cfg.gemini_emergency_disabled
    )
    provider_budget = cfg.monthly_openai_budget_usd if p == "openai" else cfg.monthly_gemini_budget_usd
    p_spent = _monthly_usage_aggregates(platform=p, start=start, end=end)["total_cost_usd"]
    combined_spent = _monthly_usage_aggregates(start=start, end=end)["total_cost_usd"]

    budget_ok = True
    if emergency_disabled:
        budget_status = "emergency_disabled"
        budget_label = "Emergency Disabled"
        budget_ok = False
    elif provider_budget is not None and provider_budget > Decimal("0") and p_spent >= provider_budget and cfg.hard_limit_enabled:
        budget_status = "limit_reached"
        budget_label = f"Limit Reached (${p_spent:.2f} / ${provider_budget:.2f})"
        budget_ok = False
    elif (
        cfg.monthly_combined_budget_usd is not None
        and cfg.monthly_combined_budget_usd > Decimal("0")
        and combined_spent >= cfg.monthly_combined_budget_usd
        and cfg.hard_limit_enabled
    ):
        budget_status = "combined_limit_reached"
        budget_label = f"Combined Limit Reached (${combined_spent:.2f} / ${cfg.monthly_combined_budget_usd:.2f})"
        budget_ok = False
    elif provider_budget is not None and provider_budget > Decimal("0"):
        budget_status = "within_limit"
        budget_label = f"Within limit (${p_spent:.2f} / ${provider_budget:.2f})"
    else:
        budget_status = "unlimited"
        budget_label = "No cap configured"

    # Build blocking reasons for effective availability
    blocking_reasons: list[str] = []
    warnings: list[str] = []

    if not admin_enabled:
        blocking_reasons.append(f"{PROVIDER_LABELS[p]} is disabled in AI Provider Management.")
    if mode == "live" and not key_configured:
        blocking_reasons.append(f"{PROVIDER_ENV_KEYS[p]} is not configured in server environment variables.")
    elif not key_configured:
        warnings.append(f"{PROVIDER_ENV_KEYS[p]} is not set (required before switching to live mode).")
    if not active_model:
        blocking_reasons.append("No model identifier is configured.")
    if not runtime_rate_ok:
        blocking_reasons.append(runtime_rate_error or f"Credit rate not configured for {active_model}.")
    elif live_rate_status == "placeholder":
        warnings.append(f"Only placeholder credit rate is configured for live model '{live_model}' (blocks live mode).")
    elif live_rate_status == "missing":
        warnings.append(f"No live commercial credit rate configured for '{live_model}'.")
    if not search_ok:
        blocking_reasons.append(search_label)
    if not budget_ok:
        blocking_reasons.append(f"Spending control active: {budget_label}.")

    effective_available = len(blocking_reasons) == 0
    if not admin_enabled:
        effective_label = "Disabled"
    elif effective_available:
        effective_label = "Available"
    else:
        effective_label = "Unavailable (Prerequisites Missing)"

    return {
        "provider": p,
        "label": PROVIDER_LABELS[p],
        "env_key_name": PROVIDER_ENV_KEYS[p],
        "admin_enabled": admin_enabled,
        "api_key_configured": key_configured,
        "live_model": live_model,
        "active_model": active_model,
        "search_mode": search_mode,
        "search_available": search_ok,
        "search_label": search_label,
        "live_rate_status": live_rate_status,
        "live_rate": live_rate_obj,
        "runtime_rate_ok": runtime_rate_ok,
        "budget_status": budget_status,
        "budget_label": budget_label,
        "budget_ok": budget_ok,
        "emergency_disabled": emergency_disabled,
        "effective_available": effective_available,
        "effective_label": effective_label,
        "blocking_reasons": blocking_reasons,
        "warnings": warnings,
        "ai_provider_mode": mode,
        "updated_by": setting_row.updated_by if setting_row else None,
        "updated_at": setting_row.updated_at if setting_row else None,
        "notes": setting_row.notes if setting_row else "",
    }


def get_all_provider_statuses(*, effective_mode: Optional[str] = None) -> list[dict]:
    """Return status dicts for all supported providers (Gemini first for launch)."""
    return [get_provider_status(p, effective_mode=effective_mode) for p in SUPPORTED_PROVIDERS]


def get_selectable_providers(
    user=None,
    business=None,
    *,
    effective_mode: Optional[str] = None,
) -> list[str]:
    """Return providers that are globally effectively available AND allowed by customer plan."""
    statuses = get_all_provider_statuses(effective_mode=effective_mode)
    globally_available = [s["provider"] for s in statuses if s["effective_available"]]
    if user is None:
        return globally_available
    limits = get_plan_limits(user, business=business)
    if not limits.has_active_subscription:
        return []
    allowed_set = set(limits.allowed_platforms)
    return [p for p in globally_available if p in allowed_set]


def check_providers_enabled(
    platforms: Iterable[str],
    *,
    require_effective: bool = True,
    check_rates: bool = True,
    check_budgets: bool = True,
    effective_mode: Optional[str] = None,
) -> list[str]:
    """Validate that every requested platform is Admin-enabled (and optionally effectively ready)."""
    normalized = [str(p).strip().lower() for p in (platforms or []) if str(p).strip()]
    if not normalized:
        raise ProviderDisabledError("Please select at least one available AI provider.")
    for p in normalized:
        if p not in SUPPORTED_PROVIDERS:
            raise ProviderDisabledError(f"Unsupported AI provider: {p}.")
        st = get_provider_status(p, effective_mode=effective_mode)
        if not st["admin_enabled"]:
            raise ProviderDisabledError(
                f"{st['label']} monitoring is currently disabled by the platform administrator."
            )
        if require_effective and not st["effective_available"]:
            # Optionally defer credit-rate or budget/emergency checks so downstream checkers
            # can emit CostAlerts or raise CreditConfigurationError directly.
            reasons = []
            if st["ai_provider_mode"] == "live" and not st["api_key_configured"]:
                reasons.append(f"{st['env_key_name']} is not configured in server environment variables.")
            if not st["active_model"]:
                reasons.append("No model identifier is configured.")
            if not st["search_available"]:
                reasons.append(st["search_label"])
            if check_rates and not st["runtime_rate_ok"]:
                reasons.append(f"Credit rate not configured for {st['active_model']}.")
            if check_budgets and not st["budget_ok"]:
                reasons.append(f"Spending control active: {st['budget_label']}.")
            if reasons:
                raise ProviderDisabledError(
                    f"{st['label']} is currently unavailable: {reasons[0]}"
                )
    return normalized


def set_provider_enabled(
    provider: str,
    enabled: bool,
    *,
    actor,
    notes: str = "",
    ip_address: Optional[str] = None,
) -> tuple[AIProviderSetting, dict]:
    """Toggle Admin availability immediately with full AdminAuditLog trail (zero redeployment)."""
    from apps.subscriptions.services import log_admin_action

    p = (provider or "").strip().lower()
    if p not in SUPPORTED_PROVIDERS:
        raise ValueError(f"Unsupported provider: {provider}")

    with transaction.atomic():
        setting_obj, created = AIProviderSetting.objects.select_for_update().get_or_create(
            provider=p,
            defaults={"is_enabled": INITIAL_DEFAULTS.get(p, False)},
        )
        prev_enabled = INITIAL_DEFAULTS.get(p, False) if created else setting_obj.is_enabled
        setting_obj.is_enabled = bool(enabled)
        setting_obj.updated_by = actor
        if notes:
            setting_obj.notes = notes.strip()
        setting_obj.save(update_fields=["is_enabled", "updated_by", "notes", "updated_at"])

        log_admin_action(
            actor=actor,
            action="ai_provider.enabled" if enabled else "ai_provider.disabled",
            target_type="AIProviderSetting",
            target_id=setting_obj.id,
            target_label=PROVIDER_LABELS[p],
            previous_values={"provider": p, "is_enabled": prev_enabled},
            new_values={"provider": p, "is_enabled": bool(enabled), "notes": setting_obj.notes},
            ip_address=ip_address,
        )

    status = get_provider_status(p)
    return setting_obj, status
