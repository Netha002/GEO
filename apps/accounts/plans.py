"""Backend subscription plan limits and business/account entitlement resolution.

Entitlement precedence (explicit, deterministic):
1. When `business` is provided:
   - Check the current (`is_current=True`) subscription with `scope="business"` scoped to that exact business first.
   - If none exists, fall back to the customer's current account-wide (`scope="account"`, `business__isnull=True`) subscription.
   - A business-specific subscription whose business was deleted (`scope="business"`, `business__isnull=True`)
     NEVER becomes an account-wide subscription or grants entitlements.
2. Account-wide business count (`check_can_create_business`) ALWAYS evaluates the account-wide subscription.
3. Unassigned customers (no active assigned subscription) do NOT silently receive active paid-plan
   entitlements unless `settings.ALLOW_LEGACY_UNASSIGNED_FALLBACK` is explicitly enabled.
4. Expired, deactivated, superseded, or future-dated subscriptions never grant active entitlements.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal
from typing import Iterable, Optional

from django.conf import settings
from django.utils import timezone


class PlanLimitError(ValueError):
    """Raised when a customer action exceeds their subscription plan limits or lacks entitlement."""


@dataclass(frozen=True)
class PlanLimits:
    tier: str
    plan_name: str
    max_businesses: int
    max_questions_per_business: int
    allowed_platforms: tuple[str, ...]
    min_frequency_days: int
    max_monthly_executions: int
    monthly_questions_limit: Optional[int] = None
    max_questions_per_run: Optional[int] = None
    monthly_openai_request_limit: Optional[int] = None
    monthly_gemini_request_limit: Optional[int] = None
    monthly_search_limit: Optional[int] = None
    max_retry_attempts: int = 2
    monthly_ai_budget_usd: Optional[Decimal] = None
    monthly_ai_answer_credits: int = 0
    monthly_ai_question_gen_limit: Optional[int] = None
    historical_data_access: bool = False
    competitor_analytics_enabled: bool = False
    monthly_pdf_reports: bool = False
    has_active_subscription: bool = False
    subscription_status: str = "unassigned"
    subscription_id: Optional[int] = None
    scope: str = "none"  # "business" | "account" | "legacy_default" | "none"


DEFAULT_PLAN_LIMITS: dict[str, dict] = {
    "starter": {
        "max_businesses": 1,
        "max_questions_per_business": 10,
        "allowed_platforms": ("openai", "gemini"),
        "min_frequency_days": 7,
        "max_monthly_executions": 100,
        "historical_data_access": True,
        "competitor_analytics_enabled": True,
        "monthly_pdf_reports": True,
    },
    "growth": {
        "max_businesses": 5,
        "max_questions_per_business": 30,
        "allowed_platforms": ("openai", "gemini"),
        "min_frequency_days": 3,
        "max_monthly_executions": 1000,
        "historical_data_access": True,
        "competitor_analytics_enabled": True,
        "monthly_pdf_reports": True,
    },
    "agency": {
        "max_businesses": 20,
        "max_questions_per_business": 100,
        "allowed_platforms": ("openai", "gemini"),
        "min_frequency_days": 1,
        "max_monthly_executions": 5000,
        "historical_data_access": True,
        "competitor_analytics_enabled": True,
        "monthly_pdf_reports": True,
    },
}


def get_current_subscription(user, business=None):
    """Resolve current CustomerSubscription with deterministic business-specific precedence.

    - If `business` is provided: return current subscription with `scope="business"` for `business`
      if present, otherwise fall back to the customer's current account-wide subscription
      (`scope="account"`, `business__isnull=True`).
    - If `business` is None: return the customer's current account-wide subscription only.
      Deleted business-specific subscriptions (`scope="business"`, `business__isnull=True`)
      are strictly excluded and never expand account-wide entitlements.
    """
    if not user or not getattr(user, "is_authenticated", False):
        return None
    try:
        from apps.subscriptions.models import CustomerSubscription

        base_qs = CustomerSubscription.objects.select_related("plan", "business").filter(
            customer=user,
            is_current=True,
        )
        if business is not None:
            biz_sub = base_qs.filter(
                scope=CustomerSubscription.SCOPE_BUSINESS,
                business=business,
            ).order_by("-start_date", "-id").first()
            if biz_sub is not None:
                return biz_sub

        return base_qs.filter(
            scope=CustomerSubscription.SCOPE_ACCOUNT,
            business__isnull=True,
        ).order_by("-start_date", "-id").first()
    except Exception:
        return None


def _unassigned_limits() -> PlanLimits:
    return PlanLimits(
        tier="unassigned",
        plan_name="No Active Plan",
        max_businesses=0,
        max_questions_per_business=0,
        allowed_platforms=(),
        min_frequency_days=7,
        max_monthly_executions=0,
        historical_data_access=False,
        competitor_analytics_enabled=False,
        monthly_pdf_reports=False,
        has_active_subscription=False,
        subscription_status="unassigned",
        subscription_id=None,
        scope="none",
    )


def _opt_int(val):
    if val is None or val == "":
        return None
    return int(val)


def _opt_decimal(val):
    if val is None or val == "":
        return None
    return Decimal(str(val))


def get_plan_limits(user, business=None) -> PlanLimits:
    """Resolve effective PlanLimits for a user (optionally scoped to a specific business)."""
    profile = getattr(user, "profile", None)
    tier = (getattr(profile, "plan_tier", "starter") or "starter").strip().lower()
    overrides = getattr(settings, "PLAN_LIMITS_OVERRIDES", None) or {}

    if isinstance(overrides.get(tier), dict):
        base = dict(DEFAULT_PLAN_LIMITS.get(tier, DEFAULT_PLAN_LIMITS["starter"]))
        base.update(overrides[tier])
        profile_max_biz = getattr(profile, "max_businesses", None)
        max_businesses = (
            int(profile_max_biz)
            if isinstance(profile_max_biz, int) and profile_max_biz > 0
            else int(base["max_businesses"])
        )
        return PlanLimits(
            tier=tier,
            plan_name=tier.title(),
            max_businesses=max_businesses,
            max_questions_per_business=int(base["max_questions_per_business"]),
            allowed_platforms=tuple(p.strip().lower() for p in base["allowed_platforms"]),
            min_frequency_days=max(1, int(base["min_frequency_days"])),
            max_monthly_executions=int(base["max_monthly_executions"]),
            historical_data_access=bool(base.get("historical_data_access", True)),
            competitor_analytics_enabled=bool(base.get("competitor_analytics_enabled", True)),
            monthly_pdf_reports=bool(base.get("monthly_pdf_reports", True)),
            has_active_subscription=True,
            subscription_status="override",
            subscription_id=None,
            scope="account",
        )

    sub = get_current_subscription(user, business=business)
    if sub is not None:
        snap = sub.limits_snapshot or sub.plan.to_limits_snapshot()
        today = timezone.localdate()
        if sub.scope == sub.SCOPE_BUSINESS and sub.business_id is None:
            is_active = False
            effective_status = "business_deleted"
        elif sub.status != sub.STATUS_ACTIVE:
            is_active = False
            effective_status = sub.status
        elif sub.expiry_date < today:
            is_active = False
            effective_status = "expired"
        elif sub.start_date > today:
            is_active = False
            effective_status = "pending_start"
        else:
            is_active = True
            effective_status = "active"

        platforms = tuple(str(p).strip().lower() for p in (snap.get("allowed_platforms") or []))
        return PlanLimits(
            tier=sub.plan_code_snapshot or tier,
            plan_name=sub.plan_name_snapshot or sub.plan.name,
            max_businesses=int(snap.get("max_businesses", sub.plan.max_businesses)) if is_active else 0,
            max_questions_per_business=int(snap.get("max_questions_per_business", sub.plan.max_questions_per_business)) if is_active else 0,
            allowed_platforms=platforms if is_active else (),
            min_frequency_days=max(1, int(snap.get("monitoring_frequency_days", sub.plan.monitoring_frequency_days))),
            max_monthly_executions=int(snap.get("monthly_execution_limit", sub.plan.monthly_execution_limit)) if is_active else 0,
            monthly_questions_limit=_opt_int(snap.get("monthly_questions_limit", sub.plan.monthly_questions_limit)) if is_active else 0,
            max_questions_per_run=_opt_int(snap.get("max_questions_per_run", sub.plan.max_questions_per_run)) if is_active else 0,
            monthly_openai_request_limit=_opt_int(snap.get("monthly_openai_request_limit", sub.plan.monthly_openai_request_limit)) if is_active else 0,
            monthly_gemini_request_limit=_opt_int(snap.get("monthly_gemini_request_limit", sub.plan.monthly_gemini_request_limit)) if is_active else 0,
            monthly_search_limit=_opt_int(snap.get("monthly_search_limit", sub.plan.monthly_search_limit)) if is_active else 0,
            max_retry_attempts=int(snap.get("max_retry_attempts", sub.plan.max_retry_attempts)) if is_active else 0,
            monthly_ai_budget_usd=_opt_decimal(snap.get("monthly_ai_budget_usd", sub.plan.monthly_ai_budget_usd)) if is_active else Decimal("0.00"),
            monthly_ai_answer_credits=int(snap.get("monthly_ai_answer_credits", sub.plan.monthly_ai_answer_credits) or 0) if is_active else 0,
            monthly_ai_question_gen_limit=_opt_int(snap.get("monthly_ai_question_gen_limit", sub.plan.monthly_ai_question_gen_limit)) if is_active else 0,
            historical_data_access=bool(snap.get("historical_data_access", False)) if is_active else False,
            competitor_analytics_enabled=bool(snap.get("competitor_analytics_enabled", False)) if is_active else False,
            monthly_pdf_reports=bool(snap.get("monthly_pdf_reports", False)) if is_active else False,
            has_active_subscription=is_active,
            subscription_status=effective_status,
            subscription_id=sub.id,
            scope="business" if sub.scope == sub.SCOPE_BUSINESS else "account",
        )

    # Explicit opt-in legacy fallback ONLY (disabled by default: no silent paid-plan access!)
    if getattr(settings, "ALLOW_LEGACY_UNASSIGNED_FALLBACK", False):
        base = dict(DEFAULT_PLAN_LIMITS.get(tier, DEFAULT_PLAN_LIMITS["starter"]))
        profile_max_biz = getattr(profile, "max_businesses", None)
        max_businesses = (
            int(profile_max_biz)
            if isinstance(profile_max_biz, int) and profile_max_biz > 0
            else int(base["max_businesses"])
        )
        return PlanLimits(
            tier=tier,
            plan_name=tier.title(),
            max_businesses=max_businesses,
            max_questions_per_business=int(base["max_questions_per_business"]),
            allowed_platforms=tuple(p.strip().lower() for p in base["allowed_platforms"]),
            min_frequency_days=max(1, int(base["min_frequency_days"])),
            max_monthly_executions=int(base["max_monthly_executions"]),
            historical_data_access=bool(base.get("historical_data_access", True)),
            competitor_analytics_enabled=bool(base.get("competitor_analytics_enabled", True)),
            monthly_pdf_reports=bool(base.get("monthly_pdf_reports", True)),
            has_active_subscription=True,
            subscription_status="legacy_default",
            subscription_id=None,
            scope="legacy_default",
        )

    return _unassigned_limits()


def get_monthly_execution_usage(user, now: Optional[datetime] = None, business=None) -> int:
    """Count planned/executed ProviderExecution rows in the current calendar month.

    If `business` is provided (for a business-scoped subscription), counts only that business's
    executions; otherwise counts across all businesses owned by `user`.
    """
    from apps.monitoring.models import ProviderExecution

    current = now or timezone.now()
    tz = timezone.get_current_timezone()
    local_now = timezone.localtime(current, tz)
    month_start = timezone.make_aware(
        datetime.combine(local_now.date().replace(day=1), time.min),
        tz,
    )
    qs = ProviderExecution.objects.filter(
        monitoring_run__business__owner=user,
        monitoring_run__started_at__gte=month_start,
    )
    if business is not None:
        qs = qs.filter(monitoring_run__business=business)
    return qs.count()


def get_usage_summary(user, business=None) -> dict:
    """Return current plan limits and usage counts for display in customer & admin portals."""
    from apps.businesses.models import Business

    limits = get_plan_limits(user, business=business)
    usage_business = business if limits.scope == "business" else None
    return {
        "limits": limits,
        "businesses_used": Business.objects.filter(owner=user).count(),
        "monthly_executions_used": get_monthly_execution_usage(user, business=usage_business),
    }


def check_subscription_active(user, business=None) -> PlanLimits:
    limits = get_plan_limits(user, business=business)
    if not limits.has_active_subscription:
        if limits.subscription_status == "unassigned":
            raise PlanLimitError(
                "No active subscription is assigned to your account yet. "
                "Please contact your administrator to have a plan assigned."
            )
        raise PlanLimitError(
            f"Your {limits.plan_name} subscription is currently {limits.subscription_status}. "
            "Please contact your administrator to renew or reactivate your subscription."
        )
    return limits


def check_can_create_business(user) -> None:
    """Always evaluates the account-wide subscription for total business count."""
    from apps.businesses.models import Business

    limits = check_subscription_active(user, business=None)
    current = Business.objects.filter(owner=user).count()
    if current >= limits.max_businesses:
        raise PlanLimitError(
            f"Your {limits.plan_name} plan allows up to {limits.max_businesses} business(es) "
            f"(currently using {current}). Please remove an unused business or contact Admin to upgrade."
        )


def check_can_add_questions(business, add_count: int = 1) -> int:
    limits = check_subscription_active(business.owner, business=business)
    current = business.geo_prompts.filter(is_active=True).count()
    remaining = limits.max_questions_per_business - current
    if remaining <= 0 or (add_count == 1 and remaining < 1):
        raise PlanLimitError(
            f"Your {limits.plan_name} plan allows up to {limits.max_questions_per_business} "
            f"active benchmark question(s) per business (currently {current})."
        )
    return remaining


def check_allowed_platforms(user, platforms: Iterable[str], business=None) -> list[str]:
    limits = check_subscription_active(user, business=business)
    normalized = [str(p).strip().lower() for p in platforms if str(p).strip()]
    if not normalized:
        raise PlanLimitError("Please select at least one AI platform.")
    disallowed = [p for p in normalized if p not in limits.allowed_platforms]
    if disallowed:
        allowed_str = ", ".join(p.upper() for p in limits.allowed_platforms) or "None"
        disallowed_str = ", ".join(p.upper() for p in disallowed)
        raise PlanLimitError(
            f"Platform(s) {disallowed_str} are not included in your {limits.plan_name} plan. "
            f"Allowed platforms: {allowed_str}."
        )
    return normalized


def check_monitoring_frequency(user, frequency_days: int, business=None) -> None:
    limits = check_subscription_active(user, business=business)
    if frequency_days < limits.min_frequency_days:
        raise PlanLimitError(
            f"Your {limits.plan_name} plan requires monitoring intervals of at least "
            f"{limits.min_frequency_days} day(s) (requested {frequency_days} day(s))."
        )


def check_monthly_execution_quota(user, planned_executions: int, business=None, now: Optional[datetime] = None) -> None:
    limits = check_subscription_active(user, business=business)
    usage_business = business if limits.scope == "business" else None
    used = get_monthly_execution_usage(user, now=now, business=usage_business)
    if used + planned_executions > limits.max_monthly_executions:
        remaining = max(0, limits.max_monthly_executions - used)
        raise PlanLimitError(
            f"Monthly execution limit reached for your {limits.plan_name} plan: "
            f"{used}/{limits.max_monthly_executions} used ({remaining} remaining, "
            f"{planned_executions} required for this run)."
        )


def check_report_access(business) -> PlanLimits:
    limits = check_subscription_active(business.owner, business=business)
    if not limits.monthly_pdf_reports:
        raise PlanLimitError(
            f"Monthly PDF reports are not enabled on your {limits.plan_name} plan."
        )
    return limits


def check_historical_data_access(user, business=None) -> PlanLimits:
    limits = check_subscription_active(user, business=business)
    if not limits.historical_data_access:
        raise PlanLimitError(
            f"Historical data access is not enabled on your {limits.plan_name} plan."
        )
    return limits


def check_competitor_analytics_access(user, business=None) -> PlanLimits:
    limits = check_subscription_active(user, business=business)
    if not limits.competitor_analytics_enabled:
        raise PlanLimitError(
            f"Competitor analytics are not enabled on your {limits.plan_name} plan."
        )
    return limits
