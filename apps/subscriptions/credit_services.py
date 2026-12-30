"""Transactional, row-locked, immutable-ledger AI Answer Credit accounting services.

Strict separation of accounting dimensions:
- Customer-facing AI Answer Credits (this module) control product consumption using
  Admin-configured provider/model/operation credit rates.
- Internal platform provider costs (`cost_tracking.py` / `APIUsageLog`) track actual USD/INR
  estimated API costs separately. This module NEVER exposes USD/INR costs to customers.
"""
from __future__ import annotations

import calendar
import logging
import os
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, Optional

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from apps.accounts.plans import PlanLimitError, get_current_subscription, get_plan_limits
from apps.monitoring.models import APIUsageLog, MonitoringRun, ProviderExecution
from apps.subscriptions.models import (
    CreditBalance,
    CreditTransaction,
    CustomerSubscription,
    ProviderCreditRate,
    SubscriptionHistory,
)

logger = logging.getLogger(__name__)

TWO_DP = Decimal("0.01")
ZERO = Decimal("0.00")


def _q2(val) -> Decimal:
    return Decimal(str(val if val is not None else "0")).quantize(TWO_DP, rounding=ROUND_HALF_UP)


class InsufficientCreditsError(PlanLimitError):
    """Raised when available AI Answer Credits cannot cover a requested monitoring run."""


class CreditConfigurationError(PlanLimitError):
    """Raised when no active ProviderCreditRate exists for a provider/model/operation combo."""


def resolve_provider_model(platform: str, effective_mode: Optional[str] = None) -> str:
    """Resolve the model identifier matching `ProviderFactory.get_provider` without hitting external APIs."""
    plat = (platform or "").strip().lower()
    mode = (effective_mode or getattr(settings, "AI_PROVIDER_MODE", None) or os.getenv("AI_PROVIDER_MODE", "mock")).strip().lower()
    if mode == "mock":
        return "gpt-4o-mini-mock" if plat == "openai" else "gemini-2.5-flash-mock"
    if plat == "openai":
        return (getattr(settings, "OPENAI_MODEL", None) or os.getenv("OPENAI_MODEL", "gpt-4o-mini")).strip()
    return (getattr(settings, "GEMINI_MODEL", None) or os.getenv("GEMINI_MODEL", "gemini-2.5-flash")).strip()


def resolve_search_mode(platform: str) -> str:
    """Resolve search vs non-search mode matching provider configuration."""
    plat = (platform or "").strip().lower()
    if plat == "openai":
        req_ws = os.getenv("OPENAI_REQUIRE_WEB_SEARCH", "True").strip().lower() in {"1", "true", "yes"}
        return ProviderCreditRate.SEARCH_ENABLED if req_ws else ProviderCreditRate.SEARCH_NON_SEARCH
    # Gemini provider always enables Google Search grounding for benchmark answers.
    return ProviderCreditRate.SEARCH_ENABLED


def _add_one_month_clamped(d: date) -> date:
    """Advance a date by one calendar month, clamping day to the target month's length."""
    year = d.year + (1 if d.month == 12 else 0)
    month = 1 if d.month == 12 else d.month + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(d.day, last_day))


def current_sub_credit_period(
    subscription: CustomerSubscription,
    ref_date: Optional[date] = None,
) -> tuple[Optional[date], Optional[date]]:
    """Return the monthly credit period `(period_start, period_end)` covering `ref_date`.

    Multi-month and annual subscriptions are sliced into monthly periods anchored to `start_date`
    and clamped to `expiry_date`. Returns `(None, None)` if outside the subscription window.
    """
    ref = ref_date or timezone.localdate()
    if ref < subscription.start_date or ref > subscription.expiry_date:
        return None, None

    # Short/single-month subscriptions map cleanly to [start_date, expiry_date].
    slice_start = subscription.start_date
    while slice_start <= subscription.expiry_date:
        next_start = _add_one_month_clamped(slice_start)
        slice_end = min(next_start - timedelta(days=1), subscription.expiry_date)
        # Absorb a single trailing anniversary boundary day (e.g. 2026-12-22..2027-12-22)
        # so an annual subscription grants exactly 12 monthly periods instead of 13.
        if next_start == subscription.expiry_date:
            slice_end = subscription.expiry_date
        if slice_start <= ref <= slice_end:
            return slice_start, slice_end
        slice_start = next_start
    return None, None


def _expire_balance_locked(
    bal: CreditBalance,
    *,
    reason: str,
    actor=None,
    idempotency_key: str,
    mark_expired: bool = True,
) -> Decimal:
    """Expire unused `available_credits` on an already `select_for_update()`-locked CreditBalance."""
    unused = _q2(bal.available_credits)
    expired_amt = ZERO

    if unused > ZERO and not CreditTransaction.objects.filter(idempotency_key=idempotency_key).exists():
        prev_avail = unused
        bal.available_credits = ZERO
        bal.expired_credits = _q2(bal.expired_credits + unused)
        expired_amt = unused
        if mark_expired:
            bal.is_expired = True
        bal.save(update_fields=["available_credits", "expired_credits", "is_expired", "updated_at"])
        CreditTransaction.objects.create(
            balance=bal,
            customer=bal.customer,
            business=bal.business,
            business_name_snapshot=bal.business_name_snapshot,
            subscription=bal.subscription,
            transaction_type=CreditTransaction.TX_EXPIRY,
            credit_amount=-unused,
            previous_balance=prev_avail,
            resulting_balance=ZERO,
            reason=reason,
            actor=actor,
            idempotency_key=idempotency_key[:180],
        )
    elif mark_expired and not bal.is_expired:
        bal.is_expired = True
        bal.save(update_fields=["is_expired", "updated_at"])

    return expired_amt


def expire_due_credit_balances(today: Optional[date] = None) -> int:
    """Expire unused credits whose billing period has ended or whose subscription is no longer active.

    Reserved credits on in-flight monitoring runs remain untouched until settlement; if released
    after period expiry, they transition directly into `expired_credits` without rolling over.
    """
    ref_date = today or timezone.localdate()
    candidates = list(
        CreditBalance.objects.filter(is_expired=False)
        .filter(
            Q(period_end__lt=ref_date)
            | ~Q(subscription__status=CustomerSubscription.STATUS_ACTIVE)
            | Q(subscription__is_current=False)
            | Q(subscription__scope=CustomerSubscription.SCOPE_BUSINESS, subscription__business__isnull=True)
        )
        .values_list("id", flat=True)
    )
    expired_count = 0
    for bal_id in candidates:
        with transaction.atomic():
            bal = CreditBalance.objects.select_for_update(of=("self",)).select_related("subscription").get(pk=bal_id)
            if bal.is_expired:
                continue
            sub = bal.subscription
            if bal.period_end < ref_date:
                reason = f"Unused credits expired at end of billing period ({bal.period_start} to {bal.period_end})."
            elif sub.scope == CustomerSubscription.SCOPE_BUSINESS and sub.business_id is None:
                reason = "Business-specific credits expired because the associated business was deleted."
            else:
                reason = f"Unused credits expired because subscription is {sub.status}."
            amt = _expire_balance_locked(
                bal,
                reason=reason,
                idempotency_key=f"expiry:{bal.id}",
                mark_expired=True,
            )
            if amt > ZERO or bal.is_expired:
                expired_count += 1
    return expired_count


def _subscription_allowance(subscription: CustomerSubscription) -> Decimal:
    snap = subscription.limits_snapshot or {}
    raw = snap.get("monthly_ai_answer_credits", None)
    if raw is None and subscription.plan_id:
        raw = subscription.plan.monthly_ai_answer_credits
    return _q2(max(0, int(raw or 0)))


def ensure_period_credit_grant(
    subscription: Optional[CustomerSubscription],
    *,
    actor=None,
    ref_date: Optional[date] = None,
    grant_override: Optional[Decimal] = None,
    grant_reason: str = "",
) -> Optional[CreditBalance]:
    """Ensure the subscription's current billing period has its idempotent CreditBalance & grant."""
    if subscription is None:
        return None
    today = ref_date or timezone.localdate()

    with transaction.atomic():
        sub = (
            CustomerSubscription.objects.select_for_update(of=("self",))
            .select_related("plan", "business", "customer")
            .get(pk=subscription.pk)
        )
        # Never grant credits to expired, inactive, superseded, future-dated, or deleted-business subs
        if (
            sub.status != CustomerSubscription.STATUS_ACTIVE
            or not sub.is_current
            or sub.start_date > today
            or sub.expiry_date < today
            or (sub.scope == CustomerSubscription.SCOPE_BUSINESS and sub.business_id is None)
        ):
            return None

        p_start, p_end = current_sub_credit_period(sub, today)
        if not p_start or not p_end:
            return None

        bal, _ = CreditBalance.objects.get_or_create(
            subscription=sub,
            period_start=p_start,
            period_end=p_end,
            defaults={
                "customer": sub.customer,
                "scope": sub.scope,
                "business": sub.business if sub.scope == CustomerSubscription.SCOPE_BUSINESS else None,
                "business_name_snapshot": sub.business_name_snapshot if sub.scope == CustomerSubscription.SCOPE_BUSINESS else "",
            },
        )
        bal = CreditBalance.objects.select_for_update().get(pk=bal.pk)

        grant_key = f"grant:{sub.id}:{p_start.isoformat()}:{p_end.isoformat()}"
        if CreditTransaction.objects.filter(idempotency_key=grant_key).exists():
            return bal

        grant_amt = _q2(grant_override) if grant_override is not None else _subscription_allowance(sub)
        if grant_amt > ZERO and not bal.is_expired:
            prev_avail = _q2(bal.available_credits)
            new_avail = _q2(prev_avail + grant_amt)
            bal.granted_credits = _q2(bal.granted_credits + grant_amt)
            bal.available_credits = new_avail
            bal.save(update_fields=["granted_credits", "available_credits", "updated_at"])
            CreditTransaction.objects.create(
                balance=bal,
                customer=sub.customer,
                business=bal.business,
                business_name_snapshot=bal.business_name_snapshot,
                subscription=sub,
                transaction_type=CreditTransaction.TX_MONTHLY_GRANT,
                credit_amount=grant_amt,
                previous_balance=prev_avail,
                resulting_balance=new_avail,
                reason=grant_reason or (
                    f"Monthly AI Answer Credit grant for {sub.plan_name_snapshot} "
                    f"({p_start.isoformat()} to {p_end.isoformat()})."
                ),
                actor=actor,
                idempotency_key=grant_key,
            )
        return bal


def handle_subscription_transition_credits(
    old_sub: Optional[CustomerSubscription],
    new_sub: CustomerSubscription,
    action: str,
    *,
    actor=None,
) -> Optional[CreditBalance]:
    """Apply credit grant/expiry rules on subscription assignment, renewal, upgrade, or downgrade.

    Documented mid-cycle policy:
    - Assignment / Renewal: expire any remaining unused balance on `old_sub`, then grant full
      `new_sub` period allowance.
    - Mid-cycle Upgrade / Downgrade / Update within the same overlapping period: preserve
      `old_sub` consumed credits on its immutable ledger, expire unused credits on `old_sub`,
      and grant `max(0, new_allowance - old_consumed_and_reserved_in_cycle)` on `new_sub`
      to prevent double-dipping or negative balances.
    """
    old_consumed_overlap = ZERO
    overlap_actions = {
        SubscriptionHistory.ACTION_UPGRADED,
        SubscriptionHistory.ACTION_DOWNGRADED,
        SubscriptionHistory.ACTION_UPDATED,
        SubscriptionHistory.ACTION_ASSIGNED,
        SubscriptionHistory.ACTION_RENEWED,
    }
    if old_sub is not None:
        with transaction.atomic():
            open_bals = list(
                CreditBalance.objects.select_for_update()
                .filter(subscription=old_sub, is_expired=False)
                .order_by("-period_start", "-id")
            )
            for bal in open_bals:
                if (
                    action in overlap_actions
                    and bal.period_start <= new_sub.start_date <= bal.period_end
                ):
                    old_consumed_overlap += _q2(bal.consumed_credits + bal.reserved_credits)
                _expire_balance_locked(
                    bal,
                    reason=f"Unused credits expired after subscription {action} to {new_sub.plan_name_snapshot}.",
                    actor=actor,
                    idempotency_key=f"expiry:bal:{bal.id}:to:{new_sub.id}",
                    mark_expired=True,
                )

    today = timezone.localdate()
    new_allowance = _subscription_allowance(new_sub)
    if action in overlap_actions and old_consumed_overlap > ZERO:
        net_grant = max(ZERO, _q2(new_allowance - old_consumed_overlap))
        reason = (
            f"Mid-cycle {action} grant for {new_sub.plan_name_snapshot}: "
            f"allowance {new_allowance} minus {old_consumed_overlap} already used/reserved in overlapping cycle = {net_grant} credits."
        )
        return ensure_period_credit_grant(
            new_sub,
            actor=actor,
            ref_date=today,
            grant_override=net_grant,
            grant_reason=reason,
        )

    return ensure_period_credit_grant(
        new_sub,
        actor=actor,
        ref_date=today,
        grant_reason=(
            f"AI Answer Credit grant on subscription {action} ({new_sub.plan_name_snapshot})."
        ),
    )


def resolve_credit_rate(
    provider: str,
    model: str,
    *,
    operation_type: str = ProviderCreditRate.OP_ANSWER,
    search_mode: Optional[str] = None,
    as_of_date: Optional[date] = None,
    effective_mode: Optional[str] = None,
    allow_placeholder: Optional[bool] = None,
) -> ProviderCreditRate:
    """Resolve the active ProviderCreditRate. NEVER treats missing or placeholder live rates as free.

    In live mode (`allow_placeholder=False`):
    - Requires an exact `(provider, model, operation_type, search_mode)` match (no `any` fallback).
    - Rejects `is_placeholder=True` sample rates so illustrative rates can never authorize live billing.
    """
    prov = (provider or "").strip().lower()
    mod = (model or "").strip()
    ref = as_of_date or timezone.localdate()
    eff_search = search_mode or resolve_search_mode(prov)
    run_mode = (
        effective_mode or getattr(settings, "AI_PROVIDER_MODE", None) or os.getenv("AI_PROVIDER_MODE", "mock")
    ).strip().lower()
    permit_placeholder = (run_mode != "live") if allow_placeholder is None else bool(allow_placeholder)

    base_qs = ProviderCreditRate.objects.filter(
        provider=prov,
        model__iexact=mod,
        operation_type=operation_type,
        is_active=True,
        effective_from__lte=ref,
    ).filter(Q(effective_to__isnull=True) | Q(effective_to__gte=ref))

    exact_match = base_qs.filter(search_mode=eff_search).order_by("-effective_from", "-id").first()
    if exact_match is None and permit_placeholder and eff_search != ProviderCreditRate.SEARCH_ANY:
        exact_match = base_qs.filter(search_mode=ProviderCreditRate.SEARCH_ANY).order_by("-effective_from", "-id").first()

    if exact_match is None:
        raise CreditConfigurationError(
            f"No active AI Answer Credit rate is configured for {prov.upper()} model '{mod}' "
            f"(operation={operation_type}, search_mode={eff_search}). "
            "Execution is blocked until an administrator configures an exact commercial credit rate."
        )

    if not permit_placeholder and exact_match.is_placeholder:
        # Check if a non-placeholder commercial rate also exists on the same date before failing.
        commercial = (
            base_qs.filter(search_mode=eff_search, is_placeholder=False)
            .order_by("-effective_from", "-id")
            .first()
        )
        if commercial is not None:
            return commercial
        raise CreditConfigurationError(
            f"Only an illustrative placeholder credit rate ({exact_match.version_label}) is configured for "
            f"{prov.upper()} model '{mod}' (operation={operation_type}, search_mode={eff_search}). "
            "Placeholder rates cannot authorize live customer monitoring; configure a verified commercial rate first."
        )
    return exact_match


def estimate_run_credits(
    business,
    platforms: Iterable[str],
    question_count: int,
    *,
    effective_mode: Optional[str] = None,
    ensure_grant: bool = True,
) -> dict:
    """Return customer-facing credit estimation for a planned monitoring run (NO USD/INR costs)."""
    q_count = max(0, int(question_count or 0))
    norm_platforms = [str(p).strip().lower() for p in (platforms or []) if str(p).strip()]
    sub = get_current_subscription(business.owner, business=business)
    limits = get_plan_limits(business.owner, business=business)

    bal = None
    pending_grant = False
    if sub is not None and limits.has_active_subscription:
        if ensure_grant:
            bal = ensure_period_credit_grant(sub)
        else:
            p_start, p_end = current_sub_credit_period(sub)
            if p_start and p_end:
                bal = CreditBalance.objects.filter(
                    subscription=sub, period_start=p_start, period_end=p_end
                ).first()
                if bal is None and _subscription_allowance(sub) > ZERO:
                    pending_grant = True

    per_provider = []
    missing_rates = []
    total_required = ZERO

    for p in norm_platforms:
        model = resolve_provider_model(p, effective_mode=effective_mode)
        s_mode = resolve_search_mode(p)
        try:
            rate = resolve_credit_rate(p, model, search_mode=s_mode, effective_mode=effective_mode)
            subtotal = _q2(rate.credits_per_unit * Decimal(q_count))
            total_required = _q2(total_required + subtotal)
            per_provider.append(
                {
                    "provider": p,
                    "model": model,
                    "search_mode": s_mode,
                    "rate_per_answer": rate.credits_per_unit,
                    "rate_version": rate.version_label,
                    "questions": q_count,
                    "required": subtotal,
                    "configured": True,
                }
            )
        except CreditConfigurationError as exc:
            missing_rates.append({"provider": p, "model": model, "error": str(exc)})
            per_provider.append(
                {
                    "provider": p,
                    "model": model,
                    "search_mode": s_mode,
                    "rate_per_answer": None,
                    "rate_version": "",
                    "questions": q_count,
                    "required": None,
                    "configured": False,
                }
            )

    if bal is not None:
        available = _q2(bal.available_credits)
        reserved = _q2(bal.reserved_credits)
    elif pending_grant and sub is not None:
        available = _subscription_allowance(sub)
        reserved = ZERO
    else:
        available = ZERO
        reserved = ZERO
    remaining_after = _q2(available - total_required)
    sufficient = (
        limits.has_active_subscription
        and not missing_rates
        and (bal is not None or pending_grant)
        and available >= total_required
    )

    error_message = ""
    if not limits.has_active_subscription:
        error_message = "No active subscription is assigned for this business."
    elif missing_rates:
        error_message = missing_rates[0]["error"]
    elif (bal is None and not pending_grant) or available < total_required:
        error_message = (
            f"Insufficient AI Answer Credits: {total_required} required, {available} available"
            + (f" ({reserved} currently reserved)." if reserved > ZERO else ".")
        )

    return {
        "question_count": q_count,
        "platforms": norm_platforms,
        "per_provider": per_provider,
        "missing_rates": missing_rates,
        "total_required": total_required,
        "available": available,
        "reserved": reserved,
        "remaining_after": remaining_after,
        "sufficient": sufficient,
        "has_active_subscription": limits.has_active_subscription,
        "subscription": sub,
        "balance": bal,
        "scope_label": bal.scope_label if bal else ("Business-Specific" if limits.scope == "business" else "Account-Wide"),
        "period_start": bal.period_start if bal else None,
        "period_end": bal.period_end if bal else None,
        "error_message": error_message,
    }


def _recalc_run_credit_totals(run: MonitoringRun) -> None:
    agg = run.executions.aggregate(
        res=Sum("credits_reserved"),
        con=Sum("credits_consumed"),
        rel=Sum("credits_released"),
    )
    MonitoringRun.objects.filter(pk=run.pk).update(
        credits_reserved=_q2(agg["res"] or ZERO),
        credits_consumed=_q2(agg["con"] or ZERO),
        credits_released=_q2(agg["rel"] or ZERO),
    )


def reserve_credits_for_run(
    run: MonitoringRun,
    executions: list[ProviderExecution],
    *,
    effective_mode: Optional[str] = None,
    actor=None,
) -> dict:
    """Atomically reserve credits for every planned execution using row-level locking.

    Must run inside `transaction.atomic()` (e.g. `create_monitoring_run`) so any
    `InsufficientCreditsError` or `CreditConfigurationError` rolls back the run cleanly.
    """
    business = run.business
    sub = get_current_subscription(business.owner, business=business)
    if sub is None:
        raise InsufficientCreditsError(
            "No active subscription is assigned for this business. Contact your administrator."
        )

    # Resolve & freeze rates per platform BEFORE mutating balances (blocks unconfigured rates!).
    req_date = (run.started_at.date() if run.started_at else timezone.localdate())
    unique_platforms = sorted({ex.platform for ex in executions})
    rates_by_platform: dict[str, tuple[ProviderCreditRate, str]] = {}
    for p in unique_platforms:
        model = resolve_provider_model(p, effective_mode=effective_mode)
        rate = resolve_credit_rate(
            p,
            model,
            search_mode=resolve_search_mode(p),
            as_of_date=req_date,
            effective_mode=effective_mode,
        )
        rates_by_platform[p] = (rate, model)

    bal = ensure_period_credit_grant(sub, actor=actor, ref_date=req_date)
    if bal is None:
        raise InsufficientCreditsError(
            f"No active AI Answer Credit period exists for subscription '{sub.plan_name_snapshot}'."
        )

    # Row-level lock serializing concurrent monitoring runs against the same credit pool.
    locked_bal = CreditBalance.objects.select_for_update().get(pk=bal.pk)

    pending_execs = []
    total_required = ZERO
    for ex in executions:
        reserve_key = f"reserve:exec:{ex.id}"
        if CreditTransaction.objects.filter(idempotency_key=reserve_key).exists():
            continue
        rate, model = rates_by_platform[ex.platform]
        pending_execs.append((ex, rate, model, reserve_key))
        total_required = _q2(total_required + rate.credits_per_unit)

    if total_required > ZERO and locked_bal.available_credits < total_required:
        raise InsufficientCreditsError(
            f"Insufficient AI Answer Credits for your {sub.plan_name_snapshot} ({locked_bal.scope_label}) pool: "
            f"{total_required} credit(s) required, {locked_bal.available_credits} available "
            f"({locked_bal.reserved_credits} currently reserved). "
            "Contact your administrator for a plan upgrade or manual credit top-up."
        )

    running_avail = _q2(locked_bal.available_credits)
    for ex, rate, model, reserve_key in pending_execs:
        amt = _q2(rate.credits_per_unit)
        prev_avail = running_avail
        new_avail = _q2(prev_avail - amt)
        running_avail = new_avail
        locked_bal.available_credits = new_avail
        locked_bal.reserved_credits = _q2(locked_bal.reserved_credits + amt)

        CreditTransaction.objects.create(
            balance=locked_bal,
            customer=business.owner,
            business=business,
            business_name_snapshot=business.name,
            subscription=sub,
            monitoring_run=run,
            provider_execution=ex,
            credit_rate=rate,
            provider=ex.platform,
            model_identifier=model,
            rate_applied=amt,
            transaction_type=CreditTransaction.TX_RESERVATION,
            credit_amount=-amt,
            previous_balance=prev_avail,
            resulting_balance=new_avail,
            reason=f"Reserved for Run #{run.id} execution #{ex.id} ({ex.platform.upper()} / {model}, rate {rate.version_label}).",
            actor=actor,
            idempotency_key=reserve_key,
        )
        ProviderExecution.objects.filter(pk=ex.id).update(
            credit_rate=rate,
            credit_rate_snapshot=amt,
            credits_reserved=amt,
            credit_status=ProviderExecution.CREDIT_RESERVED,
            model_identifier=ex.model_identifier or model,
        )
        ex.credit_rate = rate
        ex.credit_rate_snapshot = amt
        ex.credits_reserved = amt
        ex.credit_status = ProviderExecution.CREDIT_RESERVED

    locked_bal.save(update_fields=["available_credits", "reserved_credits", "updated_at"])
    MonitoringRun.objects.filter(pk=run.pk).update(credit_subscription=sub)
    run.credit_subscription = sub
    _recalc_run_credit_totals(run)

    return {
        "subscription_id": sub.id,
        "balance_id": locked_bal.id,
        "total_reserved": total_required,
        "available_after": locked_bal.available_credits,
    }


def _find_reservation_balance_for_execution(execution_id: int) -> Optional[CreditBalance]:
    res_tx = (
        CreditTransaction.objects.filter(
            provider_execution_id=execution_id,
            transaction_type=CreditTransaction.TX_RESERVATION,
        )
        .select_related("balance")
        .first()
    )
    return res_tx.balance if res_tx else None


def commit_execution_credits(execution: ProviderExecution) -> bool:
    """Idempotently settle reserved credits into consumed credits for a usable successful answer."""
    commit_key = f"commit:exec:{execution.id}"
    with transaction.atomic():
        if CreditTransaction.objects.filter(idempotency_key=commit_key).exists():
            return False

        ex = ProviderExecution.objects.select_for_update(of=("self",)).select_related("monitoring_run__business").get(pk=execution.id)
        if ex.status != ProviderExecution.STATUS_SUCCESS:
            return False
        if ex.credit_status == ProviderExecution.CREDIT_CONSUMED:
            return False
        amt = _q2(ex.credits_reserved)
        if ex.credit_status != ProviderExecution.CREDIT_RESERVED or amt <= ZERO:
            return False

        bal_ref = _find_reservation_balance_for_execution(ex.id)
        if bal_ref is None:
            logger.warning("Cannot commit credits for execution %s: reservation transaction missing.", ex.id)
            return False

        bal = CreditBalance.objects.select_for_update().get(pk=bal_ref.pk)
        if bal.reserved_credits < amt:
            logger.error(
                "CreditBalance #%s reserved_credits (%s) < commit amt (%s) for exec #%s!",
                bal.pk,
                bal.reserved_credits,
                amt,
                ex.id,
            )
        move_amt = min(amt, _q2(bal.reserved_credits))
        bal.reserved_credits = _q2(bal.reserved_credits - move_amt)
        bal.consumed_credits = _q2(bal.consumed_credits + amt)
        bal.save(update_fields=["reserved_credits", "consumed_credits", "updated_at"])

        avail = _q2(bal.available_credits)
        try:
            CreditTransaction.objects.create(
                balance=bal,
                customer=bal.customer,
                business=ex.monitoring_run.business,
                business_name_snapshot=ex.monitoring_run.business.name,
                subscription=bal.subscription,
                monitoring_run=ex.monitoring_run,
                provider_execution=ex,
                credit_rate=ex.credit_rate,
                provider=ex.platform,
                model_identifier=ex.model_identifier,
                rate_applied=ex.credit_rate_snapshot or amt,
                transaction_type=CreditTransaction.TX_CONSUMPTION,
                credit_amount=amt,
                previous_balance=avail,
                resulting_balance=avail,
                reason=(
                    f"Committed {amt} reserved credit(s) for usable {ex.platform.upper()} answer "
                    f"(Run #{ex.monitoring_run_id}, Exec #{ex.id}); available balance unchanged since reservation."
                ),
                idempotency_key=commit_key,
            )
        except IntegrityError:
            return False

        ProviderExecution.objects.filter(pk=ex.id).update(
            credits_consumed=amt,
            credit_status=ProviderExecution.CREDIT_CONSUMED,
        )
        _recalc_run_credit_totals(ex.monitoring_run)
        return True


def release_execution_credits(execution: ProviderExecution, *, reason: str = "") -> bool:
    """Idempotently release reserved credits back to available (or expired if period ended)."""
    release_key = f"release:exec:{execution.id}"
    with transaction.atomic():
        if CreditTransaction.objects.filter(idempotency_key=release_key).exists():
            return False

        ex = ProviderExecution.objects.select_for_update(of=("self",)).select_related("monitoring_run__business").get(pk=execution.id)
        if ex.status in {ProviderExecution.STATUS_RUNNING, ProviderExecution.STATUS_SUCCESS}:
            return False
        if ex.credit_status in {ProviderExecution.CREDIT_CONSUMED, ProviderExecution.CREDIT_RELEASED, ProviderExecution.CREDIT_NONE}:
            return False
        amt = _q2(ex.credits_reserved)
        if amt <= ZERO:
            return False

        bal_ref = _find_reservation_balance_for_execution(ex.id)
        if bal_ref is None:
            logger.warning("Cannot release credits for execution %s: reservation transaction missing.", ex.id)
            return False

        bal = CreditBalance.objects.select_for_update().get(pk=bal_ref.pk)
        if bal.reserved_credits < amt:
            logger.error(
                "CreditBalance #%s reserved_credits (%s) < release amt (%s) for exec #%s!",
                bal.pk,
                bal.reserved_credits,
                amt,
                ex.id,
            )
        move_amt = min(amt, _q2(bal.reserved_credits))
        bal.reserved_credits = _q2(bal.reserved_credits - move_amt)

        prev_avail = _q2(bal.available_credits)
        period_ended = bal.is_expired or bal.period_end < timezone.localdate()
        if period_ended:
            # No rollover past period expiry.
            bal.expired_credits = _q2(bal.expired_credits + amt)
            new_avail = prev_avail
            note_suffix = " (billing period ended; expired without rollover)"
        else:
            bal.available_credits = _q2(prev_avail + amt)
            bal.released_credits = _q2(bal.released_credits + amt)
            new_avail = bal.available_credits
            note_suffix = ""
        bal.save(update_fields=["reserved_credits", "available_credits", "released_credits", "expired_credits", "updated_at"])

        try:
            CreditTransaction.objects.create(
                balance=bal,
                customer=bal.customer,
                business=ex.monitoring_run.business,
                business_name_snapshot=ex.monitoring_run.business.name,
                subscription=bal.subscription,
                monitoring_run=ex.monitoring_run,
                provider_execution=ex,
                credit_rate=ex.credit_rate,
                provider=ex.platform,
                model_identifier=ex.model_identifier,
                rate_applied=ex.credit_rate_snapshot or amt,
                transaction_type=CreditTransaction.TX_RELEASE,
                credit_amount=amt if not period_ended else ZERO,
                previous_balance=prev_avail,
                resulting_balance=new_avail,
                reason=(
                    f"Released {amt} reserved credit(s) for failed/aborted {ex.platform.upper()} execution "
                    f"(Run #{ex.monitoring_run_id}, Exec #{ex.id}){': ' + reason if reason else ''}{note_suffix}."
                ),
                idempotency_key=release_key,
            )
        except IntegrityError:
            return False

        ProviderExecution.objects.filter(pk=ex.id).update(
            credits_released=amt,
            credit_status=ProviderExecution.CREDIT_RELEASED,
        )
        _recalc_run_credit_totals(ex.monitoring_run)
        return True


def recover_abandoned_credit_reservations(run: Optional[MonitoringRun] = None) -> dict:
    """Reconcile any terminal executions whose reserved credits were not settled due to interruption."""
    qs = ProviderExecution.objects.filter(credit_status=ProviderExecution.CREDIT_RESERVED)
    if run is not None:
        qs = qs.filter(monitoring_run=run)

    committed = 0
    released = 0
    terminal_fail = {
        ProviderExecution.STATUS_FAILED,
        ProviderExecution.STATUS_RATE_LIMITED,
        ProviderExecution.STATUS_TIMEOUT,
    }
    for ex in qs.select_related("monitoring_run"):
        if ex.status == ProviderExecution.STATUS_SUCCESS:
            if commit_execution_credits(ex):
                committed += 1
        elif ex.status in terminal_fail:
            if release_execution_credits(ex, reason=f"Recovery settlement ({ex.status})"):
                released += 1
    return {"committed": committed, "released": released}


@transaction.atomic
def admin_grant_or_adjust_credits(
    *,
    customer,
    subscription: CustomerSubscription,
    credit_amount: Decimal,
    transaction_type: str,
    reason: str,
    actor,
    ip_address: Optional[str] = None,
) -> CreditTransaction:
    """Manual Admin credit top-up or controlled adjustment with immutable ledger + AdminAuditLog."""
    from apps.subscriptions.services import log_admin_action

    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValueError("A reason or reference is required for every manual credit adjustment.")
    if subscription.customer_id != customer.id:
        raise ValueError("Selected subscription does not belong to the selected customer.")
    if subscription.scope == CustomerSubscription.SCOPE_BUSINESS and subscription.business_id is None:
        raise ValueError("Cannot adjust credits on a business-specific subscription whose business was deleted.")

    valid_types = {
        CreditTransaction.TX_BONUS_GRANT,
        CreditTransaction.TX_ADMIN_ADJUSTMENT,
        CreditTransaction.TX_CORRECTION,
    }
    if transaction_type not in valid_types:
        raise ValueError(f"Unsupported manual credit transaction type: {transaction_type}")

    amt = _q2(credit_amount)
    if transaction_type == CreditTransaction.TX_BONUS_GRANT and amt <= ZERO:
        raise ValueError("Manual bonus credit grants must be greater than zero.")
    if amt == ZERO:
        raise ValueError("Credit adjustment amount cannot be zero.")

    bal = ensure_period_credit_grant(subscription, actor=actor)
    if bal is None:
        bal = CreditBalance.objects.filter(subscription=subscription).order_by("-period_start", "-id").first()
    if bal is None:
        raise ValueError(
            "Selected subscription has no active billing period or credit balance to adjust. "
            "Ensure the subscription is active and within its start/expiry dates."
        )

    bal = CreditBalance.objects.select_for_update().get(pk=bal.pk)
    prev_avail = _q2(bal.available_credits)
    new_avail = _q2(prev_avail + amt)
    if new_avail < ZERO:
        raise ValueError(
            f"Adjustment of {amt} credits would make available balance negative "
            f"(current available: {prev_avail})."
        )

    bal.available_credits = new_avail
    if amt > ZERO:
        bal.bonus_credits = _q2(bal.bonus_credits + amt)
    else:
        # Reduce allowance cleanly without dropping bonus/granted below zero.
        reduction = abs(amt)
        from_bonus = min(reduction, _q2(bal.bonus_credits))
        bal.bonus_credits = _q2(bal.bonus_credits - from_bonus)
        rem = _q2(reduction - from_bonus)
        if rem > ZERO:
            bal.granted_credits = max(ZERO, _q2(bal.granted_credits - rem))
    bal.save(update_fields=["available_credits", "bonus_credits", "granted_credits", "updated_at"])

    tx = CreditTransaction.objects.create(
        balance=bal,
        customer=customer,
        business=bal.business,
        business_name_snapshot=bal.business_name_snapshot,
        subscription=subscription,
        transaction_type=transaction_type,
        credit_amount=amt,
        previous_balance=prev_avail,
        resulting_balance=new_avail,
        reason=clean_reason,
        actor=actor,
        idempotency_key=f"manual:{transaction_type}:{subscription.id}:{uuid.uuid4().hex}",
    )

    log_admin_action(
        actor=actor,
        action=f"credits.{transaction_type}",
        target_type="CreditBalance",
        target_id=bal.id,
        target_label=f"{customer.email} [{bal.scope_label}] ({amt:+} cr)",
        previous_values={"available_credits": str(prev_avail)},
        new_values={
            "available_credits": str(new_avail),
            "credit_amount": str(amt),
            "transaction_type": transaction_type,
            "scope": bal.scope,
            "subscription_id": subscription.id,
            "reason": clean_reason,
        },
        ip_address=ip_address,
    )
    return tx


def check_can_generate_ai_questions(business) -> None:
    """Enforce optional monthly_ai_question_gen_limit without deducting AI Answer Credits."""
    from apps.monitoring.services.cost_tracking import current_billing_period_bounds

    limits = get_plan_limits(business.owner, business=business)
    if not limits.has_active_subscription:
        raise PlanLimitError("An active subscription is required to use AI-assisted question generation.")
    cap = limits.monthly_ai_question_gen_limit
    if cap is None:
        return
    start, end, period_key = current_billing_period_bounds()
    qs = APIUsageLog.objects.filter(
        error_category="question_generation",
        logged_at__gte=start,
        logged_at__lt=end,
    )
    if limits.scope == "business":
        qs = qs.filter(business=business)
    else:
        qs = qs.filter(Q(customer=business.owner) | Q(customer__isnull=True, business__owner=business.owner))
    used = qs.count()
    if used >= cap:
        raise PlanLimitError(
            f"Monthly AI-assisted question generation limit reached for your {limits.plan_name} plan "
            f"({used}/{cap} used in {period_key}). Template-based generation remains available."
        )


def record_non_monitoring_ai_usage(
    *,
    business,
    platform: str,
    model: str,
    operation_type: str,
    status: str,
    usage_info=None,
    latency_ms: int = 0,
    is_mock: bool = False,
    error_summary: str = "",
) -> APIUsageLog:
    """Log non-monitoring AI calls in internal APIUsageLog WITHOUT deducting AI Answer Credits."""
    from apps.monitoring.services.cost_tracking import calculate_usage_cost, get_budget_config, resolve_pricing

    now = timezone.now()
    cfg = get_budget_config()
    pricing = resolve_pricing(platform, model, as_of_date=now.date())
    cost = calculate_usage_cost(
        usage_info,
        pricing,
        status=status,
        provider=platform,
        inr_rate=cfg.usd_to_inr_rate,
    )
    return APIUsageLog.objects.create(
        customer=business.owner,
        business=business,
        monitoring_run=None,
        execution=None,
        attempt_number=1,
        platform=platform,
        model_identifier=model,
        status=status,
        http_status=200 if status == ProviderExecution.STATUS_SUCCESS else None,
        error_category=operation_type,
        input_tokens=usage_info.input_tokens if usage_info else None,
        output_tokens=usage_info.output_tokens if usage_info else None,
        cached_input_tokens=usage_info.cached_input_tokens if usage_info else None,
        reasoning_tokens=usage_info.reasoning_tokens if usage_info else None,
        total_tokens=usage_info.total_tokens if usage_info else None,
        search_calls=0,
        latency_ms=int(latency_ms or 0),
        is_mock=is_mock,
        pricing_rule=cost.pricing_rule,
        pricing_version=cost.pricing_version,
        token_cost_usd=cost.token_cost_usd,
        search_cost_usd=cost.search_cost_usd,
        other_cost_usd=cost.other_cost_usd,
        total_cost_usd=cost.total_cost_usd,
        currency=cost.currency,
        cost_basis=cost.cost_basis,
        inr_conversion_rate_snapshot=cost.inr_rate,
        is_finalized=True,
        raw_usage_metadata={"operation_type": operation_type, "deducts_answer_credits": False},
        error_summary=(error_summary or "")[:500],
        logged_at=now,
    )


def get_customer_credit_dashboard_data(user, *, allow_grant: bool = False) -> dict:
    """Return strictly tenant-scoped AI Answer Credit metrics (ZERO internal USD/INR costs!).

    Read-only by default (`allow_grant=False`) so GET requests never write to the database.
    Period grants and expiries run inside subscription lifecycle services, monitoring POSTs,
    and the scheduled Celery reconciliation task.
    """
    if allow_grant:
        expire_due_credit_balances()

    today = timezone.localdate()
    active_subs = list(
        CustomerSubscription.objects.select_related("plan", "business")
        .filter(
            customer=user,
            is_current=True,
            status=CustomerSubscription.STATUS_ACTIVE,
        )
        .exclude(scope=CustomerSubscription.SCOPE_BUSINESS, business__isnull=True)
        .order_by("scope", "business__name", "-start_date", "-id")
    )
    pool_rows = []
    pending_grant_count = 0
    for sub in active_subs:
        if allow_grant:
            bal = ensure_period_credit_grant(sub)
        else:
            p_start, p_end = current_sub_credit_period(sub, today)
            bal = (
                CreditBalance.objects.filter(
                    subscription=sub, period_start=p_start, period_end=p_end, is_expired=False
                ).first()
                if (p_start and p_end)
                else None
            )
            if bal is None and p_start and p_end and _subscription_allowance(sub) > ZERO:
                pending_grant_count += 1
        if bal is not None:
            pool_rows.append({"subscription": sub, "balance": bal})

    # Include latest period totals across active pools
    account_pool = next(
        (r for r in pool_rows if r["subscription"].scope == CustomerSubscription.SCOPE_ACCOUNT),
        None,
    )
    business_pools = [
        r for r in pool_rows if r["subscription"].scope == CustomerSubscription.SCOPE_BUSINESS
    ]

    total_allowance = sum((r["balance"].total_allowance for r in pool_rows), ZERO)
    total_consumed = sum((r["balance"].consumed_credits for r in pool_rows), ZERO)
    total_reserved = sum((r["balance"].reserved_credits for r in pool_rows), ZERO)
    total_available = sum((r["balance"].available_credits for r in pool_rows), ZERO)
    util_pct = (
        min(100.0, round(float(((total_consumed + total_reserved) / total_allowance) * Decimal("100")), 1))
        if total_allowance > ZERO
        else 0.0
    )

    # Provider consumption breakdown across customer's consumption transactions in active periods
    active_bal_ids = [r["balance"].id for r in pool_rows]
    provider_qs = CreditTransaction.objects.filter(
        customer=user,
        transaction_type=CreditTransaction.TX_CONSUMPTION,
    )
    if active_bal_ids:
        period_provider_qs = provider_qs.filter(balance_id__in=active_bal_ids)
    else:
        period_provider_qs = provider_qs.none()

    from apps.monitoring.services.provider_availability import is_provider_admin_enabled

    provider_breakdown = []
    for p_key, p_label in (("gemini", "Google Gemini"), ("openai", "OpenAI")):
        agg = period_provider_qs.filter(provider=p_key).aggregate(
            answers=Count("id"),
            credits=Sum("credit_amount"),
        )
        answers = agg["answers"] or 0
        credits_val = _q2(agg["credits"] or ZERO)
        # Hide disabled providers with zero historical usage in this period; always keep historical consumption visible.
        if not is_provider_admin_enabled(p_key) and answers == 0 and credits_val == ZERO:
            continue
        provider_breakdown.append(
            {
                "provider": p_key,
                "label": p_label,
                "answers": answers,
                "credits": credits_val,
            }
        )

    # Per-business consumption breakdown (only customer's own businesses)
    biz_rows = []
    for biz in user.businesses.all().order_by("name"):
        biz_sub = get_current_subscription(user, business=biz)
        biz_bal = next((r["balance"] for r in pool_rows if r["subscription"].id == (biz_sub.id if biz_sub else None)), None)
        b_tx = CreditTransaction.objects.filter(
            customer=user,
            business=biz,
            transaction_type=CreditTransaction.TX_CONSUMPTION,
        )
        if active_bal_ids:
            b_period = b_tx.filter(balance_id__in=active_bal_ids)
        else:
            b_period = b_tx.none()
        agg = b_period.aggregate(answers=Count("id"), credits=Sum("credit_amount"))
        oa = b_period.filter(provider="openai").aggregate(credits=Sum("credit_amount"))["credits"] or ZERO
        gm = b_period.filter(provider="gemini").aggregate(credits=Sum("credit_amount"))["credits"] or ZERO
        biz_rows.append(
            {
                "business": biz,
                "scope_label": "Business-Specific" if (biz_sub and biz_sub.scope == CustomerSubscription.SCOPE_BUSINESS) else "Account-Wide",
                "answers": agg["answers"] or 0,
                "openai_credits": _q2(oa),
                "gemini_credits": _q2(gm),
                "total_credits": _q2(agg["credits"] or ZERO),
                "pool_available": biz_bal.available_credits if biz_bal else ZERO,
            }
        )

    # Next renewal date (earliest period_end + 1 day across active pools)
    primary_pool = account_pool or (business_pools[0] if business_pools else None)
    next_renewal = None
    if primary_pool:
        p_end = primary_pool["balance"].period_end
        sub = primary_pool["subscription"]
        if p_end < sub.expiry_date:
            next_renewal = p_end + timedelta(days=1)
        else:
            next_renewal = sub.expiry_date + timedelta(days=1)

    recent_transactions = list(
        CreditTransaction.objects.filter(customer=user)
        .select_related("business", "subscription", "monitoring_run")
        .order_by("-created_at", "-id")[:25]
    )

    return {
        "pool_rows": pool_rows,
        "account_pool": account_pool,
        "business_pools": business_pools,
        "primary_pool": primary_pool,
        "total_allowance": _q2(total_allowance),
        "total_consumed": _q2(total_consumed),
        "total_reserved": _q2(total_reserved),
        "total_available": _q2(total_available),
        "utilization_pct": util_pct,
        "next_renewal_date": next_renewal,
        "provider_breakdown": provider_breakdown,
        "business_rows": biz_rows,
        "recent_transactions": recent_transactions,
        "pending_grant_count": pending_grant_count,
    }


def get_model_credit_rate_coverage(as_of_date: Optional[date] = None) -> list[dict]:
    """Return commercial credit-rate readiness for currently configured live OpenAI & Gemini models."""
    ref = as_of_date or timezone.localdate()
    mode = (getattr(settings, "AI_PROVIDER_MODE", None) or os.getenv("AI_PROVIDER_MODE", "mock")).strip().lower()
    active_oa = (getattr(settings, "OPENAI_MODEL", None) or os.getenv("OPENAI_MODEL", "gpt-4o-mini")).strip()
    active_gm = (getattr(settings, "GEMINI_MODEL", None) or os.getenv("GEMINI_MODEL", "gemini-2.5-flash")).strip()
    rows = []
    for provider, model in (("openai", active_oa), ("gemini", active_gm)):
        for s_mode in (ProviderCreditRate.SEARCH_ENABLED, ProviderCreditRate.SEARCH_NON_SEARCH):
            qs = ProviderCreditRate.objects.filter(
                provider=provider,
                model__iexact=model,
                operation_type=ProviderCreditRate.OP_ANSWER,
                search_mode=s_mode,
                is_active=True,
                effective_from__lte=ref,
            ).filter(Q(effective_to__isnull=True) | Q(effective_to__gte=ref))
            commercial = qs.filter(is_placeholder=False).order_by("-effective_from", "-id").first()
            placeholder = qs.filter(is_placeholder=True).order_by("-effective_from", "-id").first()
            if commercial:
                status = "commercial"
                rate_obj = commercial
            elif placeholder:
                status = "placeholder"
                rate_obj = placeholder
            else:
                status = "missing"
                rate_obj = None
            rows.append({
                "provider": provider,
                "model": model,
                "search_mode": s_mode,
                "status": status,
                "rate": rate_obj,
                "blocks_live": status != "commercial",
                "ai_provider_mode": mode,
            })
    return rows


def check_single_operation_credit_available(
    *,
    business,
    provider: str,
    model: str,
    operation_type: str,
    effective_mode: Optional[str] = None,
) -> Decimal:
    """Pre-check credit availability BEFORE executing a paid non-monitoring AI call.

    Returns the required credit amount (0.00 when no commercial rate is configured).
    Raises `InsufficientCreditsError` when a commercial rate applies and balance is insufficient.
    """
    sub = get_current_subscription(business.owner, business=business)
    if sub is None:
        return ZERO
    try:
        rate = resolve_credit_rate(
            provider,
            model,
            operation_type=operation_type,
            search_mode=ProviderCreditRate.SEARCH_NON_SEARCH,
            effective_mode=effective_mode,
        )
    except CreditConfigurationError:
        return ZERO

    amt = _q2(rate.credits_per_unit)
    if amt <= ZERO:
        return ZERO

    p_start, p_end = current_sub_credit_period(sub)
    bal = (
        CreditBalance.objects.filter(subscription=sub, period_start=p_start, period_end=p_end).first()
        if (p_start and p_end)
        else None
    )
    if bal is None:
        if _subscription_allowance(sub) < amt:
            raise InsufficientCreditsError(
                f"Insufficient AI Answer Credits for {operation_type}: {amt} required."
            )
        return amt
    if bal.available_credits < amt:
        raise InsufficientCreditsError(
            f"Insufficient AI Answer Credits for {operation_type}: {amt} required, {bal.available_credits} available."
        )
    return amt


def consume_single_operation_credit(
    *,
    business,
    provider: str,
    model: str,
    operation_type: str,
    actor=None,
    reason: str = "",
    effective_mode: Optional[str] = None,
) -> Decimal:
    """Optionally deduct credits for a non-monitoring AI operation ONLY if an active commercial rate exists.

    - Search Console and Business Profile syncs NEVER call this function.
    - If no active commercial `ProviderCreditRate` is configured for `(provider, model, operation_type)`,
      returns `Decimal("0.00")` cleanly (documented policy: internal APIUsageLog still records the call).
    - When a rate IS configured, locks `CreditBalance` via `select_for_update()` and appends an
      immutable `TX_CONSUMPTION` entry preserving every `CreditBalance` invariant.
    """
    sub = get_current_subscription(business.owner, business=business)
    if sub is None:
        return ZERO
    try:
        rate = resolve_credit_rate(
            provider,
            model,
            operation_type=operation_type,
            search_mode=ProviderCreditRate.SEARCH_NON_SEARCH,
            effective_mode=effective_mode,
        )
    except CreditConfigurationError:
        return ZERO

    amt = _q2(rate.credits_per_unit)
    if amt <= ZERO:
        return ZERO

    with transaction.atomic():
        bal = ensure_period_credit_grant(sub, actor=actor)
        if bal is None:
            raise InsufficientCreditsError(
                f"No active AI Answer Credit period exists for subscription '{sub.plan_name_snapshot}'."
            )
        locked_bal = CreditBalance.objects.select_for_update().get(pk=bal.pk)
        if locked_bal.available_credits < amt:
            raise InsufficientCreditsError(
                f"Insufficient AI Answer Credits for {operation_type}: {amt} required, "
                f"{locked_bal.available_credits} available."
            )
        prev_avail = _q2(locked_bal.available_credits)
        new_avail = _q2(prev_avail - amt)
        locked_bal.available_credits = new_avail
        locked_bal.consumed_credits = _q2(locked_bal.consumed_credits + amt)
        locked_bal.save(update_fields=["available_credits", "consumed_credits", "updated_at"])
        CreditTransaction.objects.create(
            balance=locked_bal,
            customer=business.owner,
            business=business,
            business_name_snapshot=business.name,
            subscription=sub,
            credit_rate=rate,
            provider=(provider or "").strip().lower(),
            model_identifier=model,
            rate_applied=amt,
            transaction_type=CreditTransaction.TX_CONSUMPTION,
            credit_amount=-amt,
            previous_balance=prev_avail,
            resulting_balance=new_avail,
            reason=reason or f"AI Growth operation ({operation_type}) on {business.name}.",
            actor=actor,
            idempotency_key=f"growth:{operation_type}:{business.id}:{uuid.uuid4().hex}",
        )
    return amt


def reconcile_credit_ledger(run: Optional[MonitoringRun] = None) -> dict:
    """Read-only reconciliation audit verifying runs, executions, balances, and ledger consistency."""
    issues: list[str] = []

    runs_qs = MonitoringRun.objects.all() if run is None else MonitoringRun.objects.filter(pk=run.pk)
    for r in runs_qs:
        agg = r.executions.aggregate(
            res=Sum("credits_reserved"),
            con=Sum("credits_consumed"),
            rel=Sum("credits_released"),
        )
        ex_res = _q2(agg["res"] or ZERO)
        ex_con = _q2(agg["con"] or ZERO)
        ex_rel = _q2(agg["rel"] or ZERO)
        if (_q2(r.credits_reserved), _q2(r.credits_consumed), _q2(r.credits_released)) != (ex_res, ex_con, ex_rel):
            issues.append(
                f"Run #{r.id} mismatch: run=({r.credits_reserved},{r.credits_consumed},{r.credits_released}) "
                f"vs execs=({ex_res},{ex_con},{ex_rel})"
            )

    exec_qs = ProviderExecution.objects.all() if run is None else ProviderExecution.objects.filter(monitoring_run=run)
    for ex in exec_qs.filter(credit_status=ProviderExecution.CREDIT_CONSUMED):
        cnt = CreditTransaction.objects.filter(
            provider_execution=ex, transaction_type=CreditTransaction.TX_CONSUMPTION
        ).count()
        if cnt != 1 or ex.status != ProviderExecution.STATUS_SUCCESS:
            issues.append(f"Exec #{ex.id} consumed anomaly: tx_count={cnt}, status={ex.status}")
    for ex in exec_qs.filter(credit_status=ProviderExecution.CREDIT_RELEASED):
        cnt = CreditTransaction.objects.filter(
            provider_execution=ex, transaction_type=CreditTransaction.TX_RELEASE
        ).count()
        if cnt != 1 or ex.status == ProviderExecution.STATUS_SUCCESS:
            issues.append(f"Exec #{ex.id} released anomaly: tx_count={cnt}, status={ex.status}")

    if run is None:
        for b in CreditBalance.objects.all():
            expected = _q2(
                b.granted_credits + b.bonus_credits - b.consumed_credits - b.reserved_credits - b.expired_credits
            )
            if expected != _q2(b.available_credits):
                issues.append(f"Balance #{b.id} invariant mismatch: expected={expected}, available={b.available_credits}")

    return {"ok": len(issues) == 0, "issue_count": len(issues), "issues": issues}
