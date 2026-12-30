"""Centralized AI provider pricing, cost calculation, spending limits, budgets, and alerts.

Financial & accounting guarantees:
- All authoritative accounting costs are stored in USD (`Decimal`, 8 decimal places).
- INR conversion is strictly presentation-only using `PlatformBudgetConfig.usd_to_inr_rate`.
- Historical `APIUsageLog` cost fields preserve the pricing version & calculated values active
  at request time — updating `ProviderPricing` NEVER recalculates historical records.
- Failed requests with no reported billable usage are marked `non_billable` with NULL costs.
- Missing pricing or missing token counts are marked `unknown` with NULL costs (never fabricated).
- Pre-execution cost estimates are never substituted for calculated post-execution run costs.
- Concurrent requests lock `PlatformBudgetConfig(pk=1)` inside `transaction.atomic()` so
  simultaneous runs cannot bypass customer limits or global spending caps.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from apps.accounts.plans import PlanLimitError, get_plan_limits
from apps.monitoring.models import (
    APIUsageLog,
    CostAlert,
    MonitoringRun,
    PlatformBudgetConfig,
    ProviderExecution,
    ProviderPricing,
)
from integrations.base_provider import UsageInfo

logger = logging.getLogger(__name__)

EIGHT_DP = Decimal("0.00000001")
TWO_DP = Decimal("0.01")
ONE_MILLION = Decimal("1000000")


def _q8(val: Decimal) -> Decimal:
    return val.quantize(EIGHT_DP, rounding=ROUND_HALF_UP)


def _safe_tz(tz_name: str):
    try:
        return ZoneInfo((tz_name or "Asia/Kolkata").strip())
    except (ZoneInfoNotFoundError, Exception):
        return timezone.get_current_timezone()


@dataclass(frozen=True)
class CostBreakdown:
    pricing_rule: Optional[ProviderPricing]
    pricing_version: str
    token_cost_usd: Optional[Decimal]
    search_cost_usd: Optional[Decimal]
    other_cost_usd: Decimal
    total_cost_usd: Optional[Decimal]
    currency: str
    cost_basis: str  # estimated | unknown | non_billable
    inr_rate: Optional[Decimal]


def get_budget_config(*, for_update: bool = False) -> PlatformBudgetConfig:
    """Fetch singleton PlatformBudgetConfig(pk=1).

    Read-only callers (`for_update=False`) never insert rows during GET requests;
    they receive an unsaved default instance if no config row exists yet.
    """
    if for_update:
        obj, _ = PlatformBudgetConfig.objects.select_for_update().get_or_create(pk=1)
        return obj
    obj = PlatformBudgetConfig.objects.filter(pk=1).first()
    return obj if obj is not None else PlatformBudgetConfig(pk=1)


def usd_to_inr(amount_usd: Optional[Decimal], rate: Optional[Decimal] = None) -> Optional[Decimal]:
    """Presentation-only USD -> INR conversion without mutating stored USD values."""
    if amount_usd is None:
        return None
    eff_rate = rate if rate is not None else get_budget_config().usd_to_inr_rate
    if eff_rate is None:
        return None
    return (Decimal(amount_usd) * Decimal(eff_rate)).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def current_billing_period_bounds(
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
) -> tuple[datetime, datetime, str]:
    """Return `(period_start, next_period_start, 'YYYY-MM')` in the configured billing timezone."""
    cfg_tz = tz_name or get_budget_config().billing_timezone
    tz = _safe_tz(cfg_tz)
    ref = timezone.localtime(now or timezone.now(), tz)
    start_date = ref.date().replace(day=1)
    if start_date.month == 12:
        next_start_date = date(start_date.year + 1, 1, 1)
    else:
        next_start_date = date(start_date.year, start_date.month + 1, 1)
    period_start = timezone.make_aware(datetime.combine(start_date, time.min), tz)
    next_period_start = timezone.make_aware(datetime.combine(next_start_date, time.min), tz)
    return period_start, next_period_start, f"{start_date.year:04d}-{start_date.month:02d}"


def day_bounds(now: Optional[datetime] = None, tz_name: Optional[str] = None) -> tuple[datetime, datetime, str]:
    cfg_tz = tz_name or get_budget_config().billing_timezone
    tz = _safe_tz(cfg_tz)
    ref = timezone.localtime(now or timezone.now(), tz)
    d = ref.date()
    start = timezone.make_aware(datetime.combine(d, time.min), tz)
    end = start + timedelta(days=1)
    return start, end, d.isoformat()


def resolve_pricing(
    provider: str,
    model: str,
    as_of_date: Optional[date] = None,
) -> Optional[ProviderPricing]:
    """Resolve the active versioned pricing rule matching `(provider, model)` on `as_of_date`."""
    prov = (provider or "").strip().lower()
    mod = (model or "").strip()
    if not prov or not mod:
        return None
    ref = as_of_date or timezone.localdate()
    qs = ProviderPricing.objects.filter(
        provider=prov,
        model__iexact=mod,
        is_active=True,
        effective_from__lte=ref,
    ).filter(Q(effective_to__isnull=True) | Q(effective_to__gte=ref))
    return qs.order_by("-effective_from", "-id").first()


def calculate_usage_cost(
    usage: Optional[UsageInfo],
    pricing: Optional[ProviderPricing],
    *,
    status: str,
    provider: str = "",
    inr_rate: Optional[Decimal] = None,
) -> CostBreakdown:
    """Calculate separate token and search estimated USD costs using Decimal precision.

    Billing assumptions (documented explicitly):
    - `input_tokens` includes `cached_input_tokens` on OpenAI Responses & Gemini; standard
      non-cached input = `max(0, input_tokens - cached_input_tokens)`.
    - If `reasoning_price_per_million > 0` and `reasoning_tokens` is exposed, reasoning tokens
      are billed at `reasoning_price_per_million` and subtracted from `output_tokens` so they
      are never double-charged. When `reasoning_price_per_million == 0`, output tokens are
      billed at `output_price_per_million` (covering reasoning tokens included in output).
    - Failed attempts reporting zero/no tokens and zero/no search actions are `non_billable`
      with NULL costs (never fabricated).
    - Missing pricing rule or missing token metadata on billable attempts yields `unknown`.
    """
    is_failed = status != ProviderExecution.STATUS_SUCCESS
    in_tok = usage.input_tokens if usage else None
    out_tok = usage.output_tokens if usage else None
    cached_tok = usage.cached_input_tokens if usage else None
    reason_tok = usage.reasoning_tokens if usage else None
    billable_search = usage.billable_search_actions if usage else None
    if billable_search is None and usage and usage.search_calls:
        # Use measured search_calls only when explicit count was captured; avoid fabricating for Gemini.
        if (provider or "").lower() == "openai":
            billable_search = usage.search_calls

    has_any_usage = any(
        v is not None and v > 0
        for v in (in_tok, out_tok, cached_tok, reason_tok, billable_search)
    )

    if is_failed and not has_any_usage:
        return CostBreakdown(
            pricing_rule=pricing,
            pricing_version=pricing.version_label if pricing else "",
            token_cost_usd=None,
            search_cost_usd=None,
            other_cost_usd=Decimal("0.00000000"),
            total_cost_usd=None,
            currency=pricing.currency if pricing else "USD",
            cost_basis=APIUsageLog.COST_BASIS_NON_BILLABLE,
            inr_rate=inr_rate,
        )

    if pricing is None:
        return CostBreakdown(
            pricing_rule=None,
            pricing_version="",
            token_cost_usd=None,
            search_cost_usd=None,
            other_cost_usd=Decimal("0.00000000"),
            total_cost_usd=None,
            currency="USD",
            cost_basis=APIUsageLog.COST_BASIS_UNKNOWN,
            inr_rate=inr_rate,
        )

    if in_tok is None and out_tok is None and (billable_search is None or billable_search == 0):
        return CostBreakdown(
            pricing_rule=pricing,
            pricing_version=pricing.version_label,
            token_cost_usd=None,
            search_cost_usd=None,
            other_cost_usd=Decimal("0.00000000"),
            total_cost_usd=None,
            currency=pricing.currency,
            cost_basis=APIUsageLog.COST_BASIS_UNKNOWN,
            inr_rate=inr_rate,
        )

    # Token cost calculation
    cached_bill = max(0, int(cached_tok or 0))
    total_in = max(0, int(in_tok or 0))
    non_cached_in = max(0, total_in - cached_bill)

    total_out = max(0, int(out_tok or 0))
    reason_bill = max(0, int(reason_tok or 0))
    if pricing.reasoning_price_per_million > Decimal("0") and reason_bill > 0:
        std_out = max(0, total_out - reason_bill)
        reason_cost = (Decimal(reason_bill) * pricing.reasoning_price_per_million) / ONE_MILLION
    else:
        std_out = total_out
        reason_cost = Decimal("0")

    token_cost = (
        (Decimal(non_cached_in) * pricing.input_price_per_million) / ONE_MILLION
        + (Decimal(cached_bill) * pricing.cached_input_price_per_million) / ONE_MILLION
        + (Decimal(std_out) * pricing.output_price_per_million) / ONE_MILLION
        + reason_cost
    )
    token_cost = _q8(token_cost)

    # Search/grounding cost calculation (separate from token cost)
    if billable_search is None:
        search_cost: Optional[Decimal] = None
        search_part = Decimal("0")
    else:
        search_cost = _q8(Decimal(max(0, int(billable_search))) * pricing.search_price_per_unit)
        search_part = search_cost

    other_cost = Decimal("0.00000000")
    total_cost = _q8(token_cost + search_part + other_cost)

    return CostBreakdown(
        pricing_rule=pricing,
        pricing_version=pricing.version_label,
        token_cost_usd=token_cost,
        search_cost_usd=search_cost,
        other_cost_usd=other_cost,
        total_cost_usd=total_cost,
        currency=pricing.currency,
        cost_basis=APIUsageLog.COST_BASIS_ESTIMATED,
        inr_rate=inr_rate,
    )


def _emit_alert(
    *,
    dedup_key: str,
    alert_type: str,
    severity: str,
    title: str,
    message: str,
    customer=None,
    business=None,
    provider: str = "",
    period_key: str = "",
    current_value: str = "",
    limit_value: str = "",
) -> Optional[CostAlert]:
    """Create a deduplicated in-app Admin alert (no duplicates for the same threshold event)."""
    try:
        alert, created = CostAlert.objects.get_or_create(
            dedup_key=dedup_key[:180],
            defaults={
                "alert_type": alert_type,
                "severity": severity,
                "customer": customer,
                "business": business,
                "provider": provider,
                "period_key": period_key,
                "title": title[:200],
                "message": message,
                "current_value": str(current_value)[:80],
                "limit_value": str(limit_value)[:80],
            },
        )
        return alert if created else None
    except IntegrityError:
        return None


def estimate_max_run_cost(
    business,
    platforms: list[str],
    question_count: int,
    *,
    avg_input_tokens: int = 500,
    avg_output_tokens: int = 1200,
    avg_searches: int = 1,
) -> dict:
    """Estimate maximum pre-execution cost for a planned run (clearly labeled as Estimate)."""
    from django.conf import settings as dj_settings

    cfg = get_budget_config()
    breakdown = {}
    total = Decimal("0.00000000")
    missing_pricing = []
    has_placeholder = False

    for raw_p in platforms:
        p = raw_p.strip().lower()
        model = (
            getattr(dj_settings, "OPENAI_MODEL", "gpt-4o-mini")
            if p == "openai"
            else getattr(dj_settings, "GEMINI_MODEL", "gemini-2.5-flash")
        )
        pricing = resolve_pricing(p, model)
        if not pricing:
            missing_pricing.append(f"{p}/{model}")
            breakdown[p] = {
                "model": model,
                "estimated_usd": None,
                "estimated_inr": None,
                "pricing_version": None,
                "is_placeholder": False,
            }
            continue
        if pricing.is_placeholder:
            has_placeholder = True
        per_q = calculate_usage_cost(
            UsageInfo(
                input_tokens=avg_input_tokens,
                output_tokens=avg_output_tokens,
                total_tokens=avg_input_tokens + avg_output_tokens,
                search_calls=avg_searches,
                search_queries_count=avg_searches,
                billable_search_actions=avg_searches,
            ),
            pricing,
            status=ProviderExecution.STATUS_SUCCESS,
            provider=p,
            inr_rate=cfg.usd_to_inr_rate,
        )
        p_cost = _q8((per_q.total_cost_usd or Decimal("0")) * max(0, int(question_count)))
        total = _q8(total + p_cost)
        breakdown[p] = {
            "model": model,
            "estimated_usd": p_cost,
            "estimated_inr": usd_to_inr(p_cost, cfg.usd_to_inr_rate),
            "pricing_version": pricing.version_label,
            "is_placeholder": pricing.is_placeholder,
        }

    return {
        "question_count": int(question_count),
        "platforms": [p.strip().lower() for p in platforms],
        "breakdown": breakdown,
        "total_estimated_usd": total if not missing_pricing or total > 0 else None,
        "total_estimated_inr": usd_to_inr(total, cfg.usd_to_inr_rate) if not missing_pricing or total > 0 else None,
        "missing_pricing": missing_pricing,
        "has_placeholder_pricing": has_placeholder,
        "assumptions": f"{avg_input_tokens} in / {avg_output_tokens} out tokens, {avg_searches} search action per question",
        "is_estimate": True,
    }


def _monthly_usage_aggregates(*, customer=None, business=None, platform: Optional[str] = None, start=None, end=None, now=None) -> dict:
    if start is None or end is None:
        start, end, _ = current_billing_period_bounds(now=now)
    qs = APIUsageLog.objects.filter(logged_at__gte=start, logged_at__lt=end)
    if customer is not None:
        qs = qs.filter(Q(customer=customer) | Q(customer__isnull=True, business__owner=customer))
    if business is not None:
        qs = qs.filter(business=business)
    if platform:
        qs = qs.filter(platform=platform)
    agg = qs.aggregate(
        requests=Count("id"),
        failed=Count("id", filter=~Q(status=ProviderExecution.STATUS_SUCCESS)),
        retries=Count("id", filter=Q(attempt_number__gt=1)),
        input_tokens=Sum("input_tokens"),
        output_tokens=Sum("output_tokens"),
        cached_tokens=Sum("cached_input_tokens"),
        reasoning_tokens=Sum("reasoning_tokens"),
        total_tokens=Sum("total_tokens"),
        search_actions=Sum("billable_search_actions"),
        search_calls=Sum("search_calls"),
        search_queries=Sum("search_queries_count"),
        token_cost=Sum("token_cost_usd"),
        search_cost=Sum("search_cost_usd"),
        total_cost=Sum("total_cost_usd"),
    )
    return {
        "requests": agg["requests"] or 0,
        "failed": agg["failed"] or 0,
        "retries": agg["retries"] or 0,
        "input_tokens": agg["input_tokens"] or 0,
        "output_tokens": agg["output_tokens"] or 0,
        "cached_tokens": agg["cached_tokens"] or 0,
        "reasoning_tokens": agg["reasoning_tokens"] or 0,
        "total_tokens": agg["total_tokens"] or 0,
        "search_actions": agg["search_actions"] if agg["search_actions"] is not None else (agg["search_calls"] or 0),
        "search_calls": agg["search_calls"] or 0,
        "search_queries": agg["search_queries"],
        "token_cost_usd": _q8(agg["token_cost"] or Decimal("0")),
        "search_cost_usd": _q8(agg["search_cost"] or Decimal("0")),
        "total_cost_usd": _q8(agg["total_cost"] or Decimal("0")),
    }


def _check_budget_threshold(
    *,
    label: str,
    spent: Decimal,
    budget: Optional[Decimal],
    warn_pct: int,
    crit_pct: int,
    hard_limit: bool,
    provider: str,
    period_key: str,
    prefix: str,
    customer=None,
    alert_sink=None,
) -> Optional[str]:
    emit = alert_sink or _emit_alert
    if budget is None or budget <= Decimal("0"):
        return None
    pct = float((spent / budget) * Decimal("100"))
    if pct >= 100.0:
        emit(
            dedup_key=f"{prefix}_exceeded:{period_key}:{customer.id if customer else 'global'}",
            alert_type=f"{prefix}_exceeded",
            severity=CostAlert.SEV_CRITICAL,
            title=f"{label} reached 100% ({period_key})",
            message=f"{label} reached ${spent:.4f} of configured ${budget:.2f} ({pct:.1f}%).",
            customer=customer,
            provider=provider,
            period_key=period_key,
            current_value=f"${spent:.4f}",
            limit_value=f"${budget:.2f}",
        )
        if hard_limit:
            return (
                f"{label} limit reached (${spent:.4f} used of ${budget:.2f} limit for {period_key}). "
                "New billable executions are blocked until Admin reviews or increases the budget."
            )
    elif pct >= crit_pct:
        emit(
            dedup_key=f"{prefix}_critical:{period_key}:{crit_pct}:{customer.id if customer else 'global'}",
            alert_type=f"{prefix}_critical",
            severity=CostAlert.SEV_CRITICAL,
            title=f"{label} critical threshold {crit_pct}% ({period_key})",
            message=f"{label} reached ${spent:.4f} of ${budget:.2f} ({pct:.1f}%).",
            customer=customer,
            provider=provider,
            period_key=period_key,
            current_value=f"${spent:.4f}",
            limit_value=f"${budget:.2f}",
        )
    elif pct >= warn_pct:
        emit(
            dedup_key=f"{prefix}_warning:{period_key}:{warn_pct}:{customer.id if customer else 'global'}",
            alert_type=f"{prefix}_warning",
            severity=CostAlert.SEV_WARNING,
            title=f"{label} warning threshold {warn_pct}% ({period_key})",
            message=f"{label} reached ${spent:.4f} of ${budget:.2f} ({pct:.1f}%).",
            customer=customer,
            provider=provider,
            period_key=period_key,
            current_value=f"${spent:.4f}",
            limit_value=f"${budget:.2f}",
        )
    return None


def _emit_alert_now(payload: dict) -> Optional[CostAlert]:
    """Persist a deduplicated CostAlert dictionary immediately (outside rolled-back transactions)."""
    return _emit_alert(**payload)


def check_spending_and_limits_before_execution(
    user,
    business,
    platforms: list[str],
    question_count: int,
    *,
    now: Optional[datetime] = None,
    planned_execution_delta: int = 0,
    is_single_attempt: bool = False,
    pending_alerts: Optional[list[dict]] = None,
) -> dict:
    """Enforce emergency disable switches, customer plan limits, and global budgets safely.

    Must be called inside `transaction.atomic()` when reserving runs/executions so concurrent
    requests serialize on `PlatformBudgetConfig(pk=1)` and cannot race past caps.
    When `pending_alerts` list is passed, alert payloads are appended to it instead of saved
    inside the transaction so callers can persist them even if `PlanLimitError` rolls back the tx.
    """
    def _record_alert(**kw):
        if pending_alerts is not None:
            pending_alerts.append(kw)
        else:
            _emit_alert(**kw)

    cfg = get_budget_config(for_update=True)
    start, end, period_key = current_billing_period_bounds(now=now, tz_name=cfg.billing_timezone)
    limits = get_plan_limits(user, business=business)
    norm_platforms = [p.strip().lower() for p in platforms if p.strip()]

    # 1. Emergency provider disable switches (backend enforced)
    for p in norm_platforms:
        if p == "openai" and cfg.openai_emergency_disabled:
            _record_alert(
                dedup_key=f"provider_disabled:openai:{day_bounds(now, cfg.billing_timezone)[2]}",
                alert_type="provider_disabled",
                severity=CostAlert.SEV_CRITICAL,
                title="OpenAI blocked by emergency disable switch",
                message="New OpenAI monitoring requests were blocked because the emergency disable switch is active.",
                provider="openai",
                period_key=period_key,
            )
            raise PlanLimitError(
                "OpenAI monitoring is temporarily disabled by platform administrator (emergency spending control)."
            )
        if p == "gemini" and cfg.gemini_emergency_disabled:
            _record_alert(
                dedup_key=f"provider_disabled:gemini:{day_bounds(now, cfg.billing_timezone)[2]}",
                alert_type="provider_disabled",
                severity=CostAlert.SEV_CRITICAL,
                title="Gemini blocked by emergency disable switch",
                message="New Gemini monitoring requests were blocked because the emergency disable switch is active.",
                provider="gemini",
                period_key=period_key,
            )
            raise PlanLimitError(
                "Gemini monitoring is temporarily disabled by platform administrator (emergency spending control)."
            )

    # 2. Per-run question limit
    if not is_single_attempt and limits.max_questions_per_run is not None and question_count > limits.max_questions_per_run:
        raise PlanLimitError(
            f"Your {limits.plan_name} plan allows at most {limits.max_questions_per_run} question(s) per run "
            f"(this run includes {question_count})."
        )

    usage_biz = business if limits.scope == "business" else None

    # 3. Monthly questions processed limit
    if not is_single_attempt and limits.monthly_questions_limit is not None:
        q_qs = ProviderExecution.objects.filter(
            monitoring_run__started_at__gte=start,
            monitoring_run__started_at__lt=end,
            monitoring_run__business__owner=user,
        )
        if usage_biz is not None:
            q_qs = q_qs.filter(monitoring_run__business=usage_biz)
        used_questions = q_qs.values("monitoring_run_id", "prompt_text_snapshot").distinct().count()
        if used_questions + question_count > limits.monthly_questions_limit:
            _record_alert(
                dedup_key=f"customer_limit_reached:questions:{user.id}:{period_key}",
                alert_type="customer_limit_reached",
                severity=CostAlert.SEV_WARNING,
                title=f"Customer monthly question limit reached: {user.email}",
                message=f"Used {used_questions}/{limits.monthly_questions_limit} questions in {period_key}.",
                customer=user,
                business=business,
                period_key=period_key,
                current_value=str(used_questions),
                limit_value=str(limits.monthly_questions_limit),
            )
            raise PlanLimitError(
                f"Monthly question limit reached for your {limits.plan_name} plan: "
                f"{used_questions}/{limits.monthly_questions_limit} used ({question_count} requested for {period_key})."
            )

    # 4. Monthly per-provider request limits
    for p, cap in (
        ("openai", limits.monthly_openai_request_limit),
        ("gemini", limits.monthly_gemini_request_limit),
    ):
        if p in norm_platforms and cap is not None:
            exec_qs = ProviderExecution.objects.filter(
                monitoring_run__started_at__gte=start,
                monitoring_run__started_at__lt=end,
                monitoring_run__business__owner=user,
                platform=p,
            )
            if usage_biz is not None:
                exec_qs = exec_qs.filter(monitoring_run__business=usage_biz)
            used_reqs = exec_qs.count()
            need = 1 if is_single_attempt else question_count
            if used_reqs + need > cap:
                _record_alert(
                    dedup_key=f"customer_limit_reached:{p}_reqs:{user.id}:{period_key}",
                    alert_type="customer_limit_reached",
                    severity=CostAlert.SEV_WARNING,
                    title=f"Customer monthly {p.upper()} request limit reached: {user.email}",
                    message=f"Used {used_reqs}/{cap} {p.upper()} requests in {period_key}.",
                    customer=user,
                    business=business,
                    provider=p,
                    period_key=period_key,
                    current_value=str(used_reqs),
                    limit_value=str(cap),
                )
                raise PlanLimitError(
                    f"Monthly {p.upper()} request limit reached for your {limits.plan_name} plan: "
                    f"{used_reqs}/{cap} used ({need} required for {period_key})."
                )

    # 5. Monthly search usage limit
    cust_agg = _monthly_usage_aggregates(customer=user, business=usage_biz, start=start, end=end)
    if limits.monthly_search_limit is not None:
        if cust_agg["search_actions"] >= limits.monthly_search_limit:
            _record_alert(
                dedup_key=f"customer_limit_reached:search:{user.id}:{period_key}",
                alert_type="customer_limit_reached",
                severity=CostAlert.SEV_WARNING,
                title=f"Customer monthly search limit reached: {user.email}",
                message=f"Used {cust_agg['search_actions']}/{limits.monthly_search_limit} search actions in {period_key}.",
                customer=user,
                business=business,
                period_key=period_key,
                current_value=str(cust_agg["search_actions"]),
                limit_value=str(limits.monthly_search_limit),
            )
            raise PlanLimitError(
                f"Monthly search/grounding limit reached for your {limits.plan_name} plan: "
                f"{cust_agg['search_actions']}/{limits.monthly_search_limit} used in {period_key}."
            )

    # 6. Customer monthly AI usage budget (USD)
    if limits.monthly_ai_budget_usd is not None and limits.monthly_ai_budget_usd > Decimal("0"):
        err = _check_budget_threshold(
            label=f"Customer {limits.plan_name} monthly AI budget",
            spent=cust_agg["total_cost_usd"],
            budget=limits.monthly_ai_budget_usd,
            warn_pct=cfg.warning_threshold_pct,
            crit_pct=cfg.critical_threshold_pct,
            hard_limit=True,
            provider="",
            period_key=period_key,
            prefix="customer_limit",
            customer=user,
            alert_sink=_record_alert,
        )
        if err:
            raise PlanLimitError(err)

    # 7. Global platform provider & combined budgets
    global_all = _monthly_usage_aggregates(start=start, end=end)
    for p, p_budget in (
        ("openai", cfg.monthly_openai_budget_usd),
        ("gemini", cfg.monthly_gemini_budget_usd),
    ):
        if p in norm_platforms and p_budget is not None:
            p_agg = _monthly_usage_aggregates(platform=p, start=start, end=end)
            err = _check_budget_threshold(
                label=f"Platform monthly {p.upper()} budget",
                spent=p_agg["total_cost_usd"],
                budget=p_budget,
                warn_pct=cfg.warning_threshold_pct,
                crit_pct=cfg.critical_threshold_pct,
                hard_limit=cfg.hard_limit_enabled,
                provider=p,
                period_key=period_key,
                prefix=f"{p}_budget",
                alert_sink=_record_alert,
            )
            if err:
                raise PlanLimitError(err)

    if cfg.monthly_combined_budget_usd is not None:
        err = _check_budget_threshold(
            label="Platform combined monthly AI budget",
            spent=global_all["total_cost_usd"],
            budget=cfg.monthly_combined_budget_usd,
            warn_pct=cfg.warning_threshold_pct,
            crit_pct=cfg.critical_threshold_pct,
            hard_limit=cfg.hard_limit_enabled,
            provider="",
            period_key=period_key,
            prefix="combined_budget",
            alert_sink=_record_alert,
        )
        if err:
            raise PlanLimitError(err)

    # 8. Daily spending threshold alert (blocks only if hard_limit_enabled)
    if cfg.daily_spending_threshold_usd is not None and cfg.daily_spending_threshold_usd > Decimal("0"):
        d_start, d_end, d_key = day_bounds(now, cfg.billing_timezone)
        daily_agg = _monthly_usage_aggregates(start=d_start, end=d_end)
        if daily_agg["total_cost_usd"] >= cfg.daily_spending_threshold_usd:
            _record_alert(
                dedup_key=f"daily_threshold_exceeded:{d_key}",
                alert_type="daily_threshold_exceeded",
                severity=CostAlert.SEV_CRITICAL,
                title=f"Daily AI spending threshold exceeded ({d_key})",
                message=(
                    f"Daily estimated AI spend reached ${daily_agg['total_cost_usd']:.4f} "
                    f"(threshold ${cfg.daily_spending_threshold_usd:.2f})."
                ),
                period_key=d_key,
                current_value=f"${daily_agg['total_cost_usd']:.4f}",
                limit_value=f"${cfg.daily_spending_threshold_usd:.2f}",
            )
            if cfg.hard_limit_enabled:
                raise PlanLimitError(
                    f"Platform daily AI spending limit reached (${daily_agg['total_cost_usd']:.4f} / "
                    f"${cfg.daily_spending_threshold_usd:.2f} for {d_key})."
                )

    return {"period_key": period_key, "inr_rate": cfg.usd_to_inr_rate}


def evaluate_post_execution_alerts(usage_log: APIUsageLog) -> None:
    """Emit deduplicated alerts after persisting an APIUsageLog (budget thresholds, failures, retries)."""
    cfg = get_budget_config()
    start, end, period_key = current_billing_period_bounds(now=usage_log.logged_at, tz_name=cfg.billing_timezone)
    p = usage_log.platform

    # Platform budgets
    if p == "openai" and cfg.monthly_openai_budget_usd:
        agg = _monthly_usage_aggregates(platform="openai", start=start, end=end)
        _check_budget_threshold(
            label="Platform monthly OPENAI budget",
            spent=agg["total_cost_usd"],
            budget=cfg.monthly_openai_budget_usd,
            warn_pct=cfg.warning_threshold_pct,
            crit_pct=cfg.critical_threshold_pct,
            hard_limit=False,
            provider="openai",
            period_key=period_key,
            prefix="openai_budget",
        )
    if p == "gemini" and cfg.monthly_gemini_budget_usd:
        agg = _monthly_usage_aggregates(platform="gemini", start=start, end=end)
        _check_budget_threshold(
            label="Platform monthly GEMINI budget",
            spent=agg["total_cost_usd"],
            budget=cfg.monthly_gemini_budget_usd,
            warn_pct=cfg.warning_threshold_pct,
            crit_pct=cfg.critical_threshold_pct,
            hard_limit=False,
            provider="gemini",
            period_key=period_key,
            prefix="gemini_budget",
        )
    if cfg.monthly_combined_budget_usd:
        all_agg = _monthly_usage_aggregates(start=start, end=end)
        _check_budget_threshold(
            label="Platform combined monthly AI budget",
            spent=all_agg["total_cost_usd"],
            budget=cfg.monthly_combined_budget_usd,
            warn_pct=cfg.warning_threshold_pct,
            crit_pct=cfg.critical_threshold_pct,
            hard_limit=False,
            provider="",
            period_key=period_key,
            prefix="combined_budget",
        )

    # Daily spending threshold
    if cfg.daily_spending_threshold_usd and cfg.daily_spending_threshold_usd > Decimal("0"):
        d_start, d_end, d_key = day_bounds(usage_log.logged_at, cfg.billing_timezone)
        d_agg = _monthly_usage_aggregates(start=d_start, end=d_end)
        if d_agg["total_cost_usd"] >= cfg.daily_spending_threshold_usd:
            _emit_alert(
                dedup_key=f"daily_threshold_exceeded:{d_key}",
                alert_type="daily_threshold_exceeded",
                severity=CostAlert.SEV_CRITICAL,
                title=f"Daily AI spending threshold exceeded ({d_key})",
                message=(
                    f"Daily estimated AI spend reached ${d_agg['total_cost_usd']:.4f} "
                    f"(threshold ${cfg.daily_spending_threshold_usd:.2f})."
                ),
                period_key=d_key,
                current_value=f"${d_agg['total_cost_usd']:.4f}",
                limit_value=f"${cfg.daily_spending_threshold_usd:.2f}",
            )

    # Customer approaching/reached limits
    customer = usage_log.customer or usage_log.business.owner
    if customer:
        limits = get_plan_limits(customer, business=usage_log.business)
        usage_biz = usage_log.business if limits.scope == "business" else None
        if limits.monthly_ai_budget_usd and limits.monthly_ai_budget_usd > Decimal("0"):
            c_agg = _monthly_usage_aggregates(customer=customer, business=usage_biz, start=start, end=end)
            _check_budget_threshold(
                label=f"Customer {customer.email} monthly AI budget",
                spent=c_agg["total_cost_usd"],
                budget=limits.monthly_ai_budget_usd,
                warn_pct=cfg.warning_threshold_pct,
                crit_pct=cfg.critical_threshold_pct,
                hard_limit=False,
                provider="",
                period_key=period_key,
                prefix="customer_limit",
                customer=customer,
            )
        if limits.max_monthly_executions > 0:
            used_execs = ProviderExecution.objects.filter(
                monitoring_run__business__owner=customer,
                monitoring_run__started_at__gte=start,
                monitoring_run__started_at__lt=end,
            )
            if usage_biz is not None:
                used_execs = used_execs.filter(monitoring_run__business=usage_biz)
            cnt = used_execs.count()
            pct = (cnt / limits.max_monthly_executions) * 100.0
            if pct >= 100.0:
                _emit_alert(
                    dedup_key=f"customer_exec_reached:{customer.id}:{period_key}",
                    alert_type="customer_limit_reached",
                    severity=CostAlert.SEV_WARNING,
                    title=f"Customer reached execution limit: {customer.email}",
                    message=f"Used {cnt}/{limits.max_monthly_executions} executions in {period_key}.",
                    customer=customer,
                    business=usage_log.business,
                    period_key=period_key,
                    current_value=str(cnt),
                    limit_value=str(limits.max_monthly_executions),
                )
            elif pct >= cfg.warning_threshold_pct:
                _emit_alert(
                    dedup_key=f"customer_exec_warn:{customer.id}:{period_key}:{cfg.warning_threshold_pct}",
                    alert_type="customer_limit_warning",
                    severity=CostAlert.SEV_WARNING,
                    title=f"Customer approaching execution limit: {customer.email}",
                    message=f"Used {cnt}/{limits.max_monthly_executions} executions ({pct:.1f}%) in {period_key}.",
                    customer=customer,
                    business=usage_log.business,
                    period_key=period_key,
                    current_value=str(cnt),
                    limit_value=str(limits.max_monthly_executions),
                )

    # Repeated provider failures (>=3 consecutive recent failures on same platform)
    if usage_log.status != ProviderExecution.STATUS_SUCCESS:
        recent_statuses = list(
            APIUsageLog.objects.filter(platform=p)
            .order_by("-logged_at", "-id")
            .values_list("status", flat=True)[:3]
        )
        if len(recent_statuses) == 3 and all(s != ProviderExecution.STATUS_SUCCESS for s in recent_statuses):
            d_key = day_bounds(usage_log.logged_at, cfg.billing_timezone)[2]
            _emit_alert(
                dedup_key=f"repeated_failures:{p}:{d_key}",
                alert_type="repeated_failures",
                severity=CostAlert.SEV_CRITICAL,
                title=f"Repeated {p.upper()} failures detected ({d_key})",
                message=f"Last 3 {p.upper()} API attempts failed consecutively (latest: {usage_log.status}).",
                provider=p,
                period_key=d_key,
                current_value="3 consecutive",
            )

    # Excessive retry activity (>=3 retries on a single day or attempt >= 3)
    if usage_log.attempt_number >= 3:
        d_key = day_bounds(usage_log.logged_at, cfg.billing_timezone)[2]
        _emit_alert(
            dedup_key=f"excessive_retries:{p}:{usage_log.monitoring_run_id or 0}:{d_key}",
            alert_type="excessive_retries",
            severity=CostAlert.SEV_WARNING,
            title=f"Excessive {p.upper()} retry activity on Run #{usage_log.monitoring_run_id}",
            message=f"Execution #{usage_log.execution_id} reached attempt #{usage_log.attempt_number}.",
            customer=customer,
            business=usage_log.business,
            provider=p,
            period_key=d_key,
            current_value=f"attempt #{usage_log.attempt_number}",
        )

    # Unusually high single-request token consumption (>25k tokens)
    if usage_log.total_tokens and usage_log.total_tokens >= 25000:
        d_key = day_bounds(usage_log.logged_at, cfg.billing_timezone)[2]
        _emit_alert(
            dedup_key=f"high_consumption:{usage_log.id}:{d_key}",
            alert_type="high_consumption",
            severity=CostAlert.SEV_WARNING,
            title=f"High token usage on {p.upper()} ({usage_log.total_tokens} tokens)",
            message=f"Single request on Run #{usage_log.monitoring_run_id} consumed {usage_log.total_tokens} tokens.",
            customer=customer,
            business=usage_log.business,
            provider=p,
            period_key=d_key,
            current_value=f"{usage_log.total_tokens} tokens",
        )


def recalculate_run_cost_summary(run: MonitoringRun) -> MonitoringRun:
    """Idempotently aggregate APIUsageLog rows onto MonitoringRun (never double-counts)."""
    logs = list(run.api_usage_logs.all())
    oa_tok = gm_tok = oa_srch = gm_srch = Decimal("0.00000000")
    in_tok = out_tok = srch_act = failed = retries = 0

    for u in logs:
        if u.status != ProviderExecution.STATUS_SUCCESS:
            failed += 1
        if u.attempt_number > 1:
            retries += 1
        in_tok += int(u.input_tokens or 0)
        out_tok += int(u.output_tokens or 0)
        if u.billable_search_actions is not None:
            srch_act += int(u.billable_search_actions)
        elif u.platform == "openai":
            srch_act += int(u.search_calls or 0)

        t_cost = u.token_cost_usd or Decimal("0")
        s_cost = (u.search_cost_usd or Decimal("0")) + (u.other_cost_usd or Decimal("0"))
        if u.platform == "openai":
            oa_tok += t_cost
            oa_srch += s_cost
        elif u.platform == "gemini":
            gm_tok += t_cost
            gm_srch += s_cost

    oa_total = _q8(oa_tok + oa_srch)
    gm_total = _q8(gm_tok + gm_srch)
    total = _q8(oa_total + gm_total)
    now = timezone.now()
    MonitoringRun.objects.filter(pk=run.pk).update(
        openai_token_cost_usd=_q8(oa_tok),
        gemini_token_cost_usd=_q8(gm_tok),
        openai_search_cost_usd=_q8(oa_srch),
        gemini_search_cost_usd=_q8(gm_srch),
        openai_total_cost_usd=oa_total,
        gemini_total_cost_usd=gm_total,
        total_cost_usd=total,
        total_input_tokens=in_tok,
        total_output_tokens=out_tok,
        total_search_actions=srch_act,
        total_api_requests=len(logs),
        failed_api_requests=failed,
        retry_attempts_count=retries,
        cost_calculated_at=now,
    )
    run.refresh_from_db(
        fields=[
            "openai_token_cost_usd",
            "gemini_token_cost_usd",
            "openai_search_cost_usd",
            "gemini_search_cost_usd",
            "openai_total_cost_usd",
            "gemini_total_cost_usd",
            "total_cost_usd",
            "total_input_tokens",
            "total_output_tokens",
            "total_search_actions",
            "total_api_requests",
            "failed_api_requests",
            "retry_attempts_count",
            "cost_calculated_at",
        ]
    )
    return run


def adjust_usage_log(
    usage_log: APIUsageLog,
    *,
    actor,
    adjustment_reason: str,
    token_cost_usd: Optional[Decimal] = None,
    search_cost_usd: Optional[Decimal] = None,
    other_cost_usd: Optional[Decimal] = None,
    ip_address: Optional[str] = None,
) -> APIUsageLog:
    """Audited Admin correction for a finalized APIUsageLog entry (never silently mutated)."""
    from apps.subscriptions.services import log_admin_action

    reason = (adjustment_reason or "").strip()
    if not reason:
        raise ValueError("An adjustment reason is required for audited cost corrections.")

    with transaction.atomic():
        locked = APIUsageLog.objects.select_for_update().get(pk=usage_log.pk)
        prev = {
            "token_cost_usd": str(locked.token_cost_usd) if locked.token_cost_usd is not None else None,
            "search_cost_usd": str(locked.search_cost_usd) if locked.search_cost_usd is not None else None,
            "other_cost_usd": str(locked.other_cost_usd),
            "total_cost_usd": str(locked.total_cost_usd) if locked.total_cost_usd is not None else None,
            "cost_basis": locked.cost_basis,
        }
        new_tok = _q8(token_cost_usd) if token_cost_usd is not None else (locked.token_cost_usd or Decimal("0"))
        new_srch = _q8(search_cost_usd) if search_cost_usd is not None else (locked.search_cost_usd or Decimal("0"))
        new_oth = _q8(other_cost_usd) if other_cost_usd is not None else (locked.other_cost_usd or Decimal("0"))
        new_tot = _q8(new_tok + new_srch + new_oth)
        locked.token_cost_usd = new_tok
        locked.search_cost_usd = new_srch
        locked.other_cost_usd = new_oth
        locked.total_cost_usd = new_tot
        locked.cost_basis = APIUsageLog.COST_BASIS_ADJUSTED
        stamp = timezone.now().strftime("%Y-%m-%d %H:%M UTC")
        note_line = f"[{stamp} by {actor.username if actor else 'system'}] {reason}"
        locked.adjustment_notes = (locked.adjustment_notes + "\n" + note_line).strip()
        locked.save(
            update_fields=[
                "token_cost_usd",
                "search_cost_usd",
                "other_cost_usd",
                "total_cost_usd",
                "cost_basis",
                "adjustment_notes",
            ]
        )
        if locked.monitoring_run_id:
            recalculate_run_cost_summary(locked.monitoring_run)
        log_admin_action(
            actor=actor,
            action="ai_usage.adjusted",
            target_type="APIUsageLog",
            target_id=locked.id,
            target_label=f"UsageLog #{locked.id} ({locked.platform})",
            previous_values=prev,
            new_values={
                "token_cost_usd": str(new_tok),
                "search_cost_usd": str(new_srch),
                "other_cost_usd": str(new_oth),
                "total_cost_usd": str(new_tot),
                "cost_basis": locked.cost_basis,
                "reason": reason,
            },
            ip_address=ip_address,
        )
    return locked


def get_customer_usage_dashboard_data(user, *, business=None, months_back: int = 6) -> dict:
    """Return strictly tenant-scoped monthly usage, costs, limits, per-business breakdown & history."""
    cfg = get_budget_config()
    start, end, period_key = current_billing_period_bounds(tz_name=cfg.billing_timezone)
    limits = get_plan_limits(user, business=business)

    overall = _monthly_usage_aggregates(customer=user, business=business, start=start, end=end)
    openai = _monthly_usage_aggregates(customer=user, business=business, platform="openai", start=start, end=end)
    gemini = _monthly_usage_aggregates(customer=user, business=business, platform="gemini", start=start, end=end)

    runs_qs = MonitoringRun.objects.filter(
        business__owner=user,
        started_at__gte=start,
        started_at__lt=end,
    )
    exec_qs = ProviderExecution.objects.filter(
        monitoring_run__business__owner=user,
        monitoring_run__started_at__gte=start,
        monitoring_run__started_at__lt=end,
    )
    if business is not None:
        runs_qs = runs_qs.filter(business=business)
        exec_qs = exec_qs.filter(monitoring_run__business=business)

    runs_count = runs_qs.count()
    questions_processed = exec_qs.values("monitoring_run_id", "prompt_text_snapshot").distinct().count()
    executions_used = exec_qs.count()

    # Per-business breakdown (only user's own businesses)
    biz_rows = []
    for biz in user.businesses.all().order_by("name"):
        b_oa = _monthly_usage_aggregates(customer=user, business=biz, platform="openai", start=start, end=end)
        b_gm = _monthly_usage_aggregates(customer=user, business=biz, platform="gemini", start=start, end=end)
        b_all = _monthly_usage_aggregates(customer=user, business=biz, start=start, end=end)
        b_runs = MonitoringRun.objects.filter(business=biz, started_at__gte=start, started_at__lt=end).count()
        b_q = ProviderExecution.objects.filter(
            monitoring_run__business=biz,
            monitoring_run__started_at__gte=start,
            monitoring_run__started_at__lt=end,
        ).values("monitoring_run_id", "prompt_text_snapshot").distinct().count()
        biz_rows.append(
            {
                "business": biz,
                "runs": b_runs,
                "questions": b_q,
                "openai_requests": b_oa["requests"],
                "gemini_requests": b_gm["requests"],
                "input_tokens": b_all["input_tokens"],
                "output_tokens": b_all["output_tokens"],
                "search_actions": b_all["search_actions"],
                "openai_cost_usd": b_oa["total_cost_usd"],
                "gemini_cost_usd": b_gm["total_cost_usd"],
                "total_cost_usd": b_all["total_cost_usd"],
                "total_cost_inr": usd_to_inr(b_all["total_cost_usd"], cfg.usd_to_inr_rate),
                "failed": b_all["failed"],
                "retries": b_all["retries"],
            }
        )

    # Historical monthly consumption (last N months in billing timezone)
    tz = _safe_tz(cfg.billing_timezone)
    cur_date = timezone.localtime(timezone.now(), tz).date().replace(day=1)
    history_rows = []
    y, m = cur_date.year, cur_date.month
    month_tuples = []
    for _ in range(months_back):
        month_tuples.append((y, m))
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    month_tuples.reverse()

    for yr, mo in month_tuples:
        m_start = timezone.make_aware(datetime(yr, mo, 1, 0, 0, 0), tz)
        if mo == 12:
            m_end = timezone.make_aware(datetime(yr + 1, 1, 1, 0, 0, 0), tz)
        else:
            m_end = timezone.make_aware(datetime(yr, mo + 1, 1, 0, 0, 0), tz)
        h_oa = _monthly_usage_aggregates(customer=user, business=business, platform="openai", start=m_start, end=m_end)
        h_gm = _monthly_usage_aggregates(customer=user, business=business, platform="gemini", start=m_start, end=m_end)
        h_all = _monthly_usage_aggregates(customer=user, business=business, start=m_start, end=m_end)
        history_rows.append(
            {
                "period": f"{yr:04d}-{mo:02d}",
                "label": date(yr, mo, 1).strftime("%b %Y"),
                "requests": h_all["requests"],
                "tokens": h_all["total_tokens"],
                "openai_cost_usd": float(h_oa["total_cost_usd"]),
                "gemini_cost_usd": float(h_gm["total_cost_usd"]),
                "total_cost_usd": float(h_all["total_cost_usd"]),
                "total_cost_inr": usd_to_inr(h_all["total_cost_usd"], cfg.usd_to_inr_rate),
            }
        )

    exec_pct = round((executions_used / limits.max_monthly_executions) * 100.0, 1) if limits.max_monthly_executions > 0 else 0.0
    budget_pct = (
        round(float((overall["total_cost_usd"] / limits.monthly_ai_budget_usd) * Decimal("100")), 1)
        if limits.monthly_ai_budget_usd and limits.monthly_ai_budget_usd > Decimal("0")
        else None
    )

    return {
        "period_key": period_key,
        "billing_timezone": cfg.billing_timezone,
        "inr_rate": cfg.usd_to_inr_rate,
        "limits": limits,
        "runs_count": runs_count,
        "questions_processed": questions_processed,
        "executions_used": executions_used,
        "executions_remaining": max(0, limits.max_monthly_executions - executions_used),
        "executions_pct": min(100.0, exec_pct),
        "budget_pct": budget_pct,
        "budget_remaining_usd": (
            max(Decimal("0.00"), limits.monthly_ai_budget_usd - overall["total_cost_usd"])
            if limits.monthly_ai_budget_usd is not None
            else None
        ),
        "overall": overall,
        "openai": openai,
        "gemini": gemini,
        "overall_inr": usd_to_inr(overall["total_cost_usd"], cfg.usd_to_inr_rate),
        "openai_inr": usd_to_inr(openai["total_cost_usd"], cfg.usd_to_inr_rate),
        "gemini_inr": usd_to_inr(gemini["total_cost_usd"], cfg.usd_to_inr_rate),
        "business_rows": biz_rows,
        "history_rows": history_rows,
    }
