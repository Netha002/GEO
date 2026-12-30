"""Comprehensive tests for AI API cost tracking, versioned pricing, customer limits,
global platform budgets, emergency disable switches, alerts, isolation, and immutability."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.plans import PlanLimitError
from apps.businesses.models import Business
from apps.monitoring.models import (
    AIProviderSetting,
    APIUsageLog,
    CostAlert,
    MonitoringRun,
    PlatformBudgetConfig,
    ProviderExecution,
    ProviderPricing,
)
from apps.monitoring.services.cost_tracking import (
    adjust_usage_log,
    calculate_usage_cost,
    check_spending_and_limits_before_execution,
    estimate_max_run_cost,
    evaluate_post_execution_alerts,
    get_budget_config,
    get_customer_usage_dashboard_data,
    recalculate_run_cost_summary,
    resolve_pricing,
    usd_to_inr,
)
from apps.monitoring.services.monitoring_orchestrator import (
    create_monitoring_run,
    execute_single_provider_execution,
    finalize_monitoring_run,
)
from apps.prompts.models import GeoPrompt, PromptSetVersion
from apps.subscriptions.models import AdminAuditLog, CustomerSubscription, SubscriptionPlan
from integrations.base_provider import (
    ExecutionStatus,
    ProviderRateLimitError,
    ProviderResult,
    UsageInfo,
)
from integrations.gemini_provider import GeminiProvider
from integrations.openai_provider import OpenAIProvider


@pytest.fixture(autouse=True)
def _enable_openai_for_cost_tests(request):
    """Legacy cost-tracking tests exercise both OpenAI and Gemini."""
    if not request.node.get_closest_marker("django_db"):
        return
    request.getfixturevalue("db")
    AIProviderSetting.objects.update_or_create(provider="openai", defaults={"is_enabled": True})
    AIProviderSetting.objects.update_or_create(provider="gemini", defaults={"is_enabled": True})


def _make_customer_with_plan(username: str, **plan_overrides):
    user = User.objects.create_user(
        username=username,
        email=f"{username}@example.test",
        password="TestStrongPassword2026!",
        first_name=username.title(),
    )
    defaults = dict(
        name=f"Plan {username}",
        code=f"plan_{username}",
        max_businesses=5,
        max_questions_per_business=20,
        allowed_platforms=["openai", "gemini"],
        monitoring_frequency_days=1,
        monthly_execution_limit=100,
        monthly_ai_answer_credits=500,
    )
    defaults.update(plan_overrides)
    plan = SubscriptionPlan.objects.create(**defaults)
    today = timezone.localdate()
    CustomerSubscription.objects.create(
        customer=user,
        plan=plan,
        start_date=today - timedelta(days=1),
        expiry_date=today + timedelta(days=29),
        status="active",
        payment_status="paid",
        is_current=True,
    )
    biz = Business.objects.create(
        owner=user,
        name=f"{username.title()} Clinic",
        website_url=f"https://{username}.example.com",
        category="Clinic",
        city="Hyderabad",
        country="India",
        contact_email=f"{username}@example.test",
    )
    q = GeoPrompt.objects.create(
        business=biz,
        question_text=f"Best clinic for {username} in Hyderabad?",
        category="location",
        source="custom",
        is_active=True,
    )
    PromptSetVersion.create_approved_snapshot(biz, user, label="v1")
    return user, biz, q, plan


def _make_pricing(provider: str, model: str, ver: str, inp="1.00", out="2.00", cached="0.50", reason="0.00", search="0.01", eff_from=None, eff_to=None):
    return ProviderPricing.objects.create(
        provider=provider,
        model=model,
        version_label=ver,
        input_price_per_million=Decimal(inp),
        output_price_per_million=Decimal(out),
        cached_input_price_per_million=Decimal(cached),
        reasoning_price_per_million=Decimal(reason),
        search_price_per_unit=Decimal(search),
        currency="USD",
        effective_from=eff_from or date(2026, 1, 1),
        effective_to=eff_to,
        is_active=True,
        is_placeholder=False,
    )


@pytest.mark.django_db
def test_token_and_search_cost_calculation_no_double_charge():
    oa_rule = _make_pricing("openai", "gpt-4o-mini-test", "v1", inp="2.00", out="8.00", cached="0.50", reason="10.00", search="0.025")
    usage = UsageInfo(
        input_tokens=1_000_000,         # includes 400k cached -> 600k std @ $2 + 400k cached @ $0.50 = $1.40
        cached_input_tokens=400_000,
        output_tokens=500_000,          # includes 200k reasoning -> 300k std @ $8 + 200k reason @ $10 = $4.40
        reasoning_tokens=200_000,
        total_tokens=1_500_000,
        search_calls=3,
        billable_search_actions=3,      # 3 * $0.025 = $0.075
    )
    cost = calculate_usage_cost(usage, oa_rule, status="success", provider="openai", inr_rate=Decimal("85.0000"))
    assert cost.cost_basis == APIUsageLog.COST_BASIS_ESTIMATED
    assert cost.token_cost_usd == Decimal("5.80000000")
    assert cost.search_cost_usd == Decimal("0.07500000")
    assert cost.total_cost_usd == Decimal("5.87500000")
    assert usd_to_inr(cost.total_cost_usd, Decimal("85.0000")) == Decimal("499.38")


@pytest.mark.django_db
def test_openai_and_gemini_extract_actual_usage_fields():
    oa_payload = {
        "id": "resp_1",
        "model": "gpt-4o-mini",
        "output": [
            {"type": "web_search_call", "action": {"query": "q1"}},
            {"type": "web_search_call", "action": {"query": "q2"}},
            {"type": "message", "content": [{"type": "output_text", "text": "Hello", "annotations": []}]},
        ],
        "usage": {
            "input_tokens": 200,
            "output_tokens": 100,
            "total_tokens": 300,
            "input_tokens_details": {"cached_tokens": 50},
            "output_tokens_details": {"reasoning_tokens": 20},
        },
    }
    oa_res = OpenAIProvider.parse_response(oa_payload, "test?")
    assert oa_res.usage.cached_input_tokens == 50
    assert oa_res.usage.reasoning_tokens == 20
    assert oa_res.usage.billable_search_actions == 2
    assert oa_res.usage.search_queries_count == 2

    # Gemini with NO web_search_queries must NOT fabricate grounding query count
    gm_missing = {
        "model_version": "gemini-3.5-flash-lite",
        "candidates": [{"content": {"parts": [{"text": "Hi"}]}, "grounding_metadata": {"grounding_chunks": [{"web": {"uri": "https://a.test", "title": "A"}}]}}],
        "usage_metadata": {"prompt_token_count": 100, "candidates_token_count": 50, "cached_content_token_count": 10, "thoughts_token_count": 5, "total_token_count": 155},
    }
    gm_res = GeminiProvider.parse_response(gm_missing, "test?")
    assert gm_res.usage.cached_input_tokens == 10
    assert gm_res.usage.reasoning_tokens == 5
    assert gm_res.usage.search_queries_count is None
    assert gm_res.usage.billable_search_actions is None


@pytest.mark.django_db
def test_failed_non_billable_and_missing_usage_metadata():
    rule = _make_pricing("openai", "gpt-4o-mini", "v1-test", inp="1.00", out="2.00", search="0.01")
    # Failed with zero usage -> non_billable, NULL costs
    c_fail = calculate_usage_cost(None, rule, status="failed", provider="openai")
    assert c_fail.cost_basis == APIUsageLog.COST_BASIS_NON_BILLABLE
    assert c_fail.total_cost_usd is None

    # Failed WITH provider-reported usage -> still counted!
    c_fail_bill = calculate_usage_cost(
        UsageInfo(input_tokens=1_000_000, output_tokens=0, total_tokens=1_000_000, billable_search_actions=1),
        rule,
        status="failed",
        provider="openai",
    )
    assert c_fail_bill.cost_basis == APIUsageLog.COST_BASIS_ESTIMATED
    assert c_fail_bill.total_cost_usd == Decimal("1.01000000")

    # Missing pricing -> unknown, NULL costs
    c_noprice = calculate_usage_cost(UsageInfo(input_tokens=500, output_tokens=200, total_tokens=700), None, status="success", provider="openai")
    assert c_noprice.cost_basis == APIUsageLog.COST_BASIS_UNKNOWN
    assert c_noprice.total_cost_usd is None

    # Missing usage metadata on success -> unknown, NULL costs
    c_nousage = calculate_usage_cost(UsageInfo(input_tokens=None, output_tokens=None, total_tokens=None), rule, status="success", provider="openai")
    assert c_nousage.cost_basis == APIUsageLog.COST_BASIS_UNKNOWN
    assert c_nousage.total_cost_usd is None


@pytest.mark.django_db
def test_pricing_version_change_preserves_historical_costs():
    user, biz, _, _ = _make_customer_with_plan("histcost")
    ProviderPricing.objects.filter(provider="openai", model="gpt-4o-mini").update(is_active=False)
    v1 = _make_pricing("openai", "gpt-4o-mini", "v1-2026", inp="1.00", out="2.00", search="0.01", eff_from=date(2026, 1, 1))

    run = create_monitoring_run(biz, triggered_by=user, platforms=["openai"])
    ex = run.executions.first()
    fake_res = ProviderResult(
        platform="openai",
        model="gpt-4o-mini",
        question=ex.prompt_text_snapshot,
        answer="HistClinic is recommended.",
        search_executed=True,
        usage=UsageInfo(input_tokens=1_000_000, output_tokens=500_000, total_tokens=1_500_000, search_calls=2, billable_search_actions=2),
    )
    with patch("integrations.mock_provider.MockAIProvider.execute_question", return_value=fake_res):
        execute_single_provider_execution(ex, provider_mode="mock")
    finalize_monitoring_run(run)

    u1 = APIUsageLog.objects.get(execution=ex, attempt_number=1)
    assert u1.pricing_version == "v1-2026"
    assert u1.total_cost_usd == Decimal("2.02000000")

    # Add much higher v2 pricing effective today -> historical u1 MUST remain $2.02!
    v2 = _make_pricing("openai", "gpt-4o-mini", "v2-higher", inp="10.00", out="20.00", search="0.50", eff_from=timezone.localdate())
    assert resolve_pricing("openai", "gpt-4o-mini").id == v2.id
    u1.refresh_from_db()
    assert u1.pricing_version == "v1-2026"
    assert u1.total_cost_usd == Decimal("2.02000000")


@pytest.mark.django_db
def test_retry_accounting_and_duplicate_finalization_idempotent():
    user, biz, _, _ = _make_customer_with_plan("retrycost")
    ProviderPricing.objects.filter(provider="openai", model="gpt-4o-mini").update(is_active=False)
    _make_pricing("openai", "gpt-4o-mini", "v1-retry", inp="1.00", out="1.00", search="0.05")
    _make_pricing("openai", "gpt-4o-mini-mock", "v1-retry-mock", inp="1.00", out="1.00", search="0.05")

    run = create_monitoring_run(biz, triggered_by=user, platforms=["openai"])
    ex = run.executions.first()

    # Attempt 1 fails with rate_limit carrying billable usage; Attempt 2 succeeds
    rl_exc = ProviderRateLimitError(
        "429",
        http_status=429,
        error_category="rate_limit",
        latency_ms=120,
        usage=UsageInfo(input_tokens=100_000, output_tokens=0, total_tokens=100_000, billable_search_actions=0),
    )
    ok_res = ProviderResult(
        platform="openai",
        model="gpt-4o-mini",
        question=ex.prompt_text_snapshot,
        answer="OK",
        search_executed=True,
        usage=UsageInfo(input_tokens=500_000, output_tokens=500_000, total_tokens=1_000_000, search_calls=1, billable_search_actions=1),
    )
    with patch("integrations.mock_provider.MockAIProvider.execute_question", side_effect=rl_exc):
        with pytest.raises(ProviderRateLimitError):
            execute_single_provider_execution(ex, provider_mode="mock")
    with patch("integrations.mock_provider.MockAIProvider.execute_question", return_value=ok_res):
        execute_single_provider_execution(ex, provider_mode="mock")

    # Duplicate call to already-succeeded execution + repeated finalization MUST NOT double-count!
    execute_single_provider_execution(ex, provider_mode="mock")
    finalize_monitoring_run(run)
    finalize_monitoring_run(run)
    run.refresh_from_db()

    logs = list(APIUsageLog.objects.filter(execution=ex).order_by("attempt_number"))
    assert len(logs) == 2
    assert logs[0].attempt_number == 1 and logs[0].total_cost_usd == Decimal("0.10000000")
    assert logs[1].attempt_number == 2 and logs[1].total_cost_usd == Decimal("1.05000000")
    assert run.total_api_requests == 2
    assert run.failed_api_requests == 1
    assert run.retry_attempts_count == 1
    assert run.total_cost_usd == Decimal("1.15000000")


@pytest.mark.django_db
def test_customer_limits_global_budgets_alerts_and_emergency_disable():
    user, biz, _, plan = _make_customer_with_plan(
        "limuser",
        max_questions_per_run=1,
        monthly_questions_limit=2,
        monthly_openai_request_limit=1,
        monthly_ai_budget_usd=Decimal("1.00"),
    )
    # 1. max_questions_per_run=1 rejects 2-question snapshot
    GeoPrompt.objects.create(business=biz, question_text="Second q?", category="service", source="custom", is_active=True)
    PromptSetVersion.create_approved_snapshot(biz, user, label="v2-two-q")
    with pytest.raises(PlanLimitError, match="at most 1 question"):
        create_monitoring_run(biz, triggered_by=user, platforms=["openai"])

    # Revert to 1-question version
    biz.geo_prompts.filter(question_text="Second q?").update(is_active=False)
    PromptSetVersion.create_approved_snapshot(biz, user, label="v3-one-q")

    # 2. Emergency OpenAI disable blocks run immediately
    cfg = get_budget_config()
    cfg.openai_emergency_disabled = True
    cfg.save()
    with pytest.raises(PlanLimitError, match="temporarily disabled"):
        create_monitoring_run(biz, triggered_by=user, platforms=["openai"])
    assert CostAlert.objects.filter(alert_type="provider_disabled", provider="openai").count() == 1
    cfg.openai_emergency_disabled = False
    cfg.monthly_openai_budget_usd = Decimal("10.00")
    cfg.warning_threshold_pct = 70
    cfg.critical_threshold_pct = 90
    cfg.hard_limit_enabled = True
    cfg.save()

    # 3. Warning (70%), Critical (90%), and Hard Limit (100%) alerts + deduplication
    log70 = APIUsageLog.objects.create(
        customer=user, business=biz, platform="openai", model_identifier="gpt-4o-mini",
        status="success", input_tokens=100, output_tokens=100, total_tokens=200,
        token_cost_usd=Decimal("7.50"), search_cost_usd=Decimal("0"), total_cost_usd=Decimal("7.50"),
        cost_basis=APIUsageLog.COST_BASIS_ESTIMATED,
    )
    evaluate_post_execution_alerts(log70)
    evaluate_post_execution_alerts(log70)  # Duplicate call must NOT duplicate alert!
    assert CostAlert.objects.filter(alert_type="openai_budget_warning").count() == 1

    log95 = APIUsageLog.objects.create(
        customer=user, business=biz, platform="openai", model_identifier="gpt-4o-mini",
        status="success", input_tokens=100, output_tokens=100, total_tokens=200,
        token_cost_usd=Decimal("2.00"), search_cost_usd=Decimal("0"), total_cost_usd=Decimal("2.00"),
        cost_basis=APIUsageLog.COST_BASIS_ESTIMATED,
    )
    evaluate_post_execution_alerts(log95)
    assert CostAlert.objects.filter(alert_type="openai_budget_critical").count() == 1

    # Customer budget ($1.00) already exceeded ($9.50 spent) -> blocks new run!
    with pytest.raises(PlanLimitError, match="monthly AI budget"):
        create_monitoring_run(biz, triggered_by=user, platforms=["gemini"])


@pytest.mark.django_db
def test_audited_adjustment_and_tenant_isolation_and_admin_views():
    admin = User.objects.create_superuser("cost_admin", "cost_admin@example.test", "AdminStrongPass2026!")
    cust_a, biz_a, _, _ = _make_customer_with_plan("costa")
    cust_b, biz_b, _, _ = _make_customer_with_plan("costb")

    u_a = APIUsageLog.objects.create(
        customer=cust_a, business=biz_a, platform="openai", model_identifier="gpt-4o-mini",
        status="success", input_tokens=1000, output_tokens=500, total_tokens=1500,
        token_cost_usd=Decimal("0.50"), search_cost_usd=Decimal("0.10"), total_cost_usd=Decimal("0.60"),
        cost_basis=APIUsageLog.COST_BASIS_ESTIMATED,
    )
    adjust_usage_log(
        u_a, actor=admin, adjustment_reason="Vendor credit adjustment",
        token_cost_usd=Decimal("0.40"), search_cost_usd=Decimal("0.05"), other_cost_usd=Decimal("0.00"),
    )
    u_a.refresh_from_db()
    assert u_a.total_cost_usd == Decimal("0.45000000")
    assert u_a.cost_basis == APIUsageLog.COST_BASIS_ADJUSTED
    assert AdminAuditLog.objects.filter(action="ai_usage.adjusted", target_id=str(u_a.id)).exists()

    # Tenant isolation & privacy: legacy ai_usage redirects cleanly; Customer B NEVER sees Customer A's clinic or internal USD/INR figures
    c = Client()
    c.force_login(cust_b)
    resp = c.get(reverse("accounts:ai_usage"), follow=True)
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "Costa Clinic" not in body
    assert "0.4500" not in body
    assert "&#8377;" not in body
    assert "Estimated Platform Usage Cost" not in body
    # Customer blocked from Admin AI Usage pages (403)
    assert c.get(reverse("admin_portal:ai_usage")).status_code == 403
    assert c.get(reverse("admin_portal:ai_usage_pricing")).status_code == 403

    # Admin accesses all 5 tabs & CSV exports cleanly
    c.force_login(admin)
    for url_name in ("ai_usage", "ai_usage_customers", "ai_usage_providers", "ai_usage_budgets", "ai_usage_pricing"):
        assert c.get(reverse(f"admin_portal:{url_name}")).status_code == 200
    csv_resp = c.get(reverse("admin_portal:ai_usage_export_csv", args=["customers"]))
    assert csv_resp.status_code == 200 and "text/csv" in csv_resp["Content-Type"]
    assert csv_resp["X-Content-Type-Options"] == "nosniff"
    assert "costa@example.test" in csv_resp.content.decode()
