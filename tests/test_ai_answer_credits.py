"""Comprehensive tests for the AI Answer Credit System (§15)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from django.db import close_old_connections
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.businesses.models import Business
from apps.monitoring.models import AIProviderSetting, APIUsageLog, MonitoringRun, ProviderExecution
from apps.monitoring.services.monitoring_orchestrator import (
    create_monitoring_run,
    execute_single_provider_execution,
    finalize_monitoring_run,
    run_monitoring_synchronously,
)
from apps.prompts.models import GeoPrompt, PromptSetVersion
from apps.subscriptions.credit_services import (
    CreditConfigurationError,
    InsufficientCreditsError,
    admin_grant_or_adjust_credits,
    check_can_generate_ai_questions,
    commit_execution_credits,
    current_sub_credit_period,
    ensure_period_credit_grant,
    estimate_run_credits,
    expire_due_credit_balances,
    get_model_credit_rate_coverage,
    reconcile_credit_ledger,
    record_non_monitoring_ai_usage,
    recover_abandoned_credit_reservations,
    release_execution_credits,
    reserve_credits_for_run,
    resolve_credit_rate,
)
from apps.subscriptions.models import (
    AdminAuditLog,
    CreditBalance,
    CreditTransaction,
    CustomerSubscription,
    ProviderCreditRate,
    SubscriptionPlan,
)
from apps.subscriptions.services import (
    assign_subscription,
    change_subscription_plan,
    deactivate_subscriptions_for_deleted_business,
)
from integrations.base_provider import ProviderError, ProviderRateLimitError, UsageInfo


@pytest.fixture(autouse=True)
def _enable_openai_for_credit_tests(request):
    """Legacy credit tests exercise both OpenAI and Gemini; opt OpenAI on per test."""
    marker = request.node.get_closest_marker("django_db")
    if not marker:
        return
    if marker.kwargs.get("transaction"):
        request.getfixturevalue("transactional_db")
    else:
        request.getfixturevalue("db")
    AIProviderSetting.objects.update_or_create(provider="openai", defaults={"is_enabled": True})
    AIProviderSetting.objects.update_or_create(provider="gemini", defaults={"is_enabled": True})


def _make_customer(username="cred_user", email=None):
    return User.objects.create_user(
        username=username,
        email=email or f"{username}@example.com",
        password="Password123!",
        role=User.ROLE_CUSTOMER,
        first_name="Cred",
        last_name=username,
    )


def _make_admin(username="cred_admin"):
    return User.objects.create_user(
        username=username,
        email=f"{username}@example.com",
        password="AdminPassword123!",
        role=User.ROLE_ADMIN,
        is_staff=True,
    )


def _make_plan(code="cred_starter", name="Cred Starter", price="1000.00", credits=100, platforms=None, qgen_limit=None):
    return SubscriptionPlan.objects.create(
        code=code,
        name=name,
        monthly_price=Decimal(price),
        annual_price=Decimal(price) * 10,
        max_businesses=5,
        max_questions_per_business=20,
        allowed_platforms=platforms or ["openai", "gemini"],
        monitoring_frequency_days=1,
        monthly_execution_limit=500,
        monthly_ai_answer_credits=credits,
        monthly_ai_question_gen_limit=qgen_limit,
        is_active=True,
    )


def _make_business(owner, name="Alpha Clinic", city="Hyderabad", question_count=2):
    biz = Business.objects.create(
        owner=owner,
        name=name,
        website_url=f"https://{name.lower().replace(' ', '')}.example.com",
        category="Clinic",
        city=city,
        state="Telangana",
        country="India",
    )
    for i in range(question_count):
        GeoPrompt.objects.create(
            business=biz,
            question_text=f"Best clinic service {i+1} for {name} in {city}?",
            category="service",
            is_active=True,
            display_order=i + 1,
        )
    PromptSetVersion.create_approved_snapshot(business=biz, user=owner, label="v1")
    return biz


def _assign_active_sub(customer, plan, *, business=None, start=None, expiry=None, actor=None):
    s = start or timezone.localdate()
    e = expiry or (s + timedelta(days=29))
    return assign_subscription(
        customer=customer,
        plan=plan,
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=plan.monthly_price,
        start_date=s,
        expiry_date=e,
        payment_status=CustomerSubscription.PAY_PENDING,
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        business=business,
        actor=actor,
    )


@pytest.mark.django_db
def test_grant_idempotency_renewal_and_expiry_no_rollover():
    admin = _make_admin()
    cust = _make_customer("grant_cust")
    plan = _make_plan(code="g_plan", name="G Plan", credits=50)
    today = timezone.localdate()

    sub = _assign_active_sub(cust, plan, start=today, expiry=today + timedelta(days=29), actor=admin)
    bal = CreditBalance.objects.get(subscription=sub)
    assert bal.granted_credits == Decimal("50.00")
    assert bal.available_credits == Decimal("50.00")

    # Repeated ensure call must NEVER duplicate grants
    bal2 = ensure_period_credit_grant(sub, actor=admin)
    assert bal2.id == bal.id
    assert bal2.available_credits == Decimal("50.00")
    assert CreditTransaction.objects.filter(
        subscription=sub, transaction_type=CreditTransaction.TX_MONTHLY_GRANT
    ).count() == 1

    # Simulate expiry of old balance & ensure no rollover on renewal
    CreditBalance.objects.filter(pk=bal.pk).update(period_end=today - timedelta(days=1))
    expired_cnt = expire_due_credit_balances(today=today)
    assert expired_cnt >= 1
    bal.refresh_from_db()
    assert bal.is_expired is True
    assert bal.available_credits == Decimal("0.00")
    assert bal.expired_credits == Decimal("50.00")

    # Renewal grants fresh 50 credits (not 100!)
    new_sub = change_subscription_plan(
        current_subscription=sub,
        new_plan=plan,
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=plan.monthly_price,
        start_date=today,
        expiry_date=today + timedelta(days=29),
        payment_status=CustomerSubscription.PAY_PENDING,
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        actor=admin,
    )
    new_bal = CreditBalance.objects.get(subscription=new_sub)
    assert new_bal.available_credits == Decimal("50.00")
    assert new_bal.granted_credits == Decimal("50.00")


@pytest.mark.django_db
def test_account_wide_vs_business_specific_pools_and_deleted_business_isolation():
    admin = _make_admin("pool_admin")
    cust = _make_customer("pool_cust")
    acct_plan = _make_plan(code="acct_p", name="Acct Plan", credits=100)
    biz_plan = _make_plan(code="biz_p", name="Biz Plan", credits=20)

    biz1 = _make_business(cust, "Biz One", question_count=1)
    biz2 = _make_business(cust, "Biz Two", question_count=1)
    biz3 = _make_business(cust, "Biz Three", question_count=1)

    acct_sub = _assign_active_sub(cust, acct_plan, actor=admin)
    biz_sub = _assign_active_sub(cust, biz_plan, business=biz2, actor=admin)

    # Biz1 & Biz3 consume from shared account-wide pool (100 cr); OpenAI=2 + Gemini=1 = 3 each
    r1 = create_monitoring_run(biz1, triggered_by=cust, platforms=["openai", "gemini"])
    run_monitoring_synchronously(r1, provider_mode="mock")
    r3 = create_monitoring_run(biz3, triggered_by=cust, platforms=["openai"])
    run_monitoring_synchronously(r3, provider_mode="mock")

    # Biz2 consumes strictly from its business-specific pool (20 cr); Gemini=1
    r2 = create_monitoring_run(biz2, triggered_by=cust, platforms=["gemini"])
    run_monitoring_synchronously(r2, provider_mode="mock")

    acct_bal = CreditBalance.objects.get(subscription=acct_sub)
    biz_bal = CreditBalance.objects.get(subscription=biz_sub)
    assert acct_bal.consumed_credits == Decimal("5.00")  # 3 (biz1) + 2 (biz3)
    assert acct_bal.available_credits == Decimal("95.00")
    assert biz_bal.consumed_credits == Decimal("1.00")   # 1 (biz2)
    assert biz_bal.available_credits == Decimal("19.00")

    # Deleting Biz2 expires business-specific credits & NEVER converts them to account-wide
    deactivate_subscriptions_for_deleted_business(biz2, actor=admin, source="test")
    biz_bal.refresh_from_db()
    acct_bal.refresh_from_db()
    assert biz_bal.is_expired is True
    assert biz_bal.available_credits == Decimal("0.00")
    assert biz_bal.expired_credits == Decimal("19.00")
    assert biz_bal.scope == CustomerSubscription.SCOPE_BUSINESS
    assert acct_bal.available_credits == Decimal("95.00")


@pytest.mark.django_db
def test_mid_cycle_upgrade_and_downgrade_prevent_double_dip():
    admin = _make_admin("mig_admin")
    cust = _make_customer("mig_cust")
    starter = _make_plan(code="mc_start", name="MC Start", price="100.00", credits=10)
    growth = _make_plan(code="mc_growth", name="MC Growth", price="300.00", credits=30)
    mini = _make_plan(code="mc_mini", name="MC Mini", price="50.00", credits=5)
    biz = _make_business(cust, "MC Biz", question_count=3)
    today = timezone.localdate()

    sub1 = _assign_active_sub(cust, starter, start=today, actor=admin)
    # Consume 6 credits (3 questions * OpenAI 2 cr)
    r = create_monitoring_run(biz, triggered_by=cust, platforms=["openai"])
    run_monitoring_synchronously(r, provider_mode="mock")
    bal1 = CreditBalance.objects.get(subscription=sub1)
    assert bal1.consumed_credits == Decimal("6.00")
    assert bal1.available_credits == Decimal("4.00")

    # Upgrade mid-cycle to 30 cr -> old 4 expire, new grant = 30 - 6 = 24
    sub2 = change_subscription_plan(
        current_subscription=sub1,
        new_plan=growth,
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=growth.monthly_price,
        start_date=today,
        expiry_date=today + timedelta(days=29),
        payment_status=CustomerSubscription.PAY_PENDING,
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        actor=admin,
    )
    bal1.refresh_from_db()
    bal2 = CreditBalance.objects.get(subscription=sub2)
    assert bal1.is_expired is True
    assert bal1.expired_credits == Decimal("4.00")
    assert bal1.consumed_credits == Decimal("6.00")  # historical preserved
    assert bal2.granted_credits == Decimal("24.00")
    assert bal2.available_credits == Decimal("24.00")

    # Consume 2 more on sub2 (total 8 in cycle? Let's consume 6 via OpenAI again on sub2)
    r2 = create_monitoring_run(biz, triggered_by=cust, platforms=["openai"])
    run_monitoring_synchronously(r2, provider_mode="mock")
    bal2.refresh_from_db()
    assert bal2.consumed_credits == Decimal("6.00")

    # Downgrade to 5 cr when 6 already consumed -> clamped to 0 (no negative!)
    sub3 = change_subscription_plan(
        current_subscription=sub2,
        new_plan=mini,
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=mini.monthly_price,
        start_date=today,
        expiry_date=today + timedelta(days=29),
        payment_status=CustomerSubscription.PAY_PENDING,
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        actor=admin,
    )
    bal3 = CreditBalance.objects.get(subscription=sub3)
    assert bal3.granted_credits == Decimal("0.00")
    assert bal3.available_credits == Decimal("0.00")


@pytest.mark.django_db
def test_provider_combinations_insufficient_balance_and_missing_rate_block():
    admin = _make_admin("prov_admin")
    cust = _make_customer("prov_cust")
    plan = _make_plan(code="prov_p", name="Prov P", credits=5)
    biz = _make_business(cust, "Prov Biz", question_count=2)
    sub = _assign_active_sub(cust, plan, actor=admin)

    # Combined: 2 Qs * (2+1) = 6 > 5 -> MUST reject & leave zero run/reservations
    with pytest.raises(InsufficientCreditsError):
        create_monitoring_run(biz, triggered_by=cust, platforms=["openai", "gemini"])
    assert MonitoringRun.objects.filter(business=biz).count() == 0
    bal = CreditBalance.objects.get(subscription=sub)
    assert bal.available_credits == Decimal("5.00")
    assert bal.reserved_credits == Decimal("0.00")

    # OpenAI-only: 2 Qs * 2 = 4 <= 5 -> OK
    r_oa = create_monitoring_run(biz, triggered_by=cust, platforms=["openai"])
    run_monitoring_synchronously(r_oa, provider_mode="mock")
    bal.refresh_from_db()
    assert bal.consumed_credits == Decimal("4.00")
    assert bal.available_credits == Decimal("1.00")

    # Deactivate Gemini mock rate -> MUST block with CreditConfigurationError (never free!)
    ProviderCreditRate.objects.filter(provider="gemini", model="gemini-2.5-flash-mock").update(is_active=False)
    with pytest.raises(CreditConfigurationError):
        create_monitoring_run(biz, triggered_by=cust, platforms=["gemini"])
    assert MonitoringRun.objects.filter(business=biz).count() == 1


@pytest.mark.django_db
def test_partial_provider_failure_releases_failed_keeps_success_and_internal_cost():
    admin = _make_admin("part_admin")
    cust = _make_customer("part_cust")
    plan = _make_plan(code="part_p", name="Part P", credits=10)
    biz = _make_business(cust, "Part Biz", question_count=1)
    sub = _assign_active_sub(cust, plan, actor=admin)

    run = create_monitoring_run(biz, triggered_by=cust, platforms=["openai", "gemini"])
    bal = CreditBalance.objects.get(subscription=sub)
    assert bal.reserved_credits == Decimal("3.00")
    assert bal.available_credits == Decimal("7.00")

    oa_exec = run.executions.get(platform="openai")
    gm_exec = run.executions.get(platform="gemini")

    # OpenAI succeeds, Gemini fails with non-retryable ProviderError reporting billable usage
    execute_single_provider_execution(oa_exec, provider_mode="mock")
    fail_usage = UsageInfo(input_tokens=50, output_tokens=0, total_tokens=50, search_calls=0)
    with patch("integrations.mock_provider.MockAIProvider.execute_question") as mock_call:
        mock_call.side_effect = ProviderError("Upstream 500", http_status=500, error_category="server_error", usage=fail_usage)
        execute_single_provider_execution(gm_exec, provider_mode="mock")

    finalize_monitoring_run(run)
    bal.refresh_from_db()
    run.refresh_from_db()
    assert run.status == MonitoringRun.STATUS_PARTIAL
    assert run.credits_reserved == Decimal("3.00")
    assert run.credits_consumed == Decimal("2.00")
    assert run.credits_released == Decimal("1.00")
    assert bal.consumed_credits == Decimal("2.00")
    assert bal.released_credits == Decimal("1.00")
    assert bal.reserved_credits == Decimal("0.00")
    assert bal.available_credits == Decimal("8.00")  # 10 - 2 consumed
    # Internal APIUsageLog still captured failed Gemini attempt's tokens!
    gm_log = APIUsageLog.objects.get(execution=gm_exec)
    assert gm_log.input_tokens == 50


@pytest.mark.django_db
def test_retry_holds_single_reservation_and_idempotent_duplicate_settlement():
    admin = _make_admin("ret_admin")
    cust = _make_customer("ret_cust")
    plan = _make_plan(code="ret_p", name="Ret P", credits=10)
    biz = _make_business(cust, "Ret Biz", question_count=1)
    sub = _assign_active_sub(cust, plan, actor=admin)

    run = create_monitoring_run(biz, triggered_by=cust, platforms=["openai"])
    ex = run.executions.get(platform="openai")

    # Attempt 1 hits rate limit -> reservation must remain held (NOT released yet!)
    with patch("integrations.mock_provider.MockAIProvider.execute_question") as mock_call:
        mock_call.side_effect = ProviderRateLimitError("429")
        with pytest.raises(ProviderRateLimitError):
            execute_single_provider_execution(ex, provider_mode="mock")
    ex.refresh_from_db()
    bal = CreditBalance.objects.get(subscription=sub)
    assert ex.credit_status == ProviderExecution.CREDIT_RESERVED
    assert bal.reserved_credits == Decimal("2.00")

    # Attempt 2 succeeds -> commits ONCE!
    execute_single_provider_execution(ex, provider_mode="mock")
    # Duplicate commit & release calls must be strict no-ops
    assert commit_execution_credits(ex) is False
    assert release_execution_credits(ex) is False
    bal.refresh_from_db()
    assert bal.consumed_credits == Decimal("2.00")
    assert bal.reserved_credits == Decimal("0.00")
    assert bal.available_credits == Decimal("8.00")
    assert CreditTransaction.objects.filter(
        provider_execution=ex, transaction_type=CreditTransaction.TX_CONSUMPTION
    ).count() == 1


@pytest.mark.django_db
def test_abandoned_reservation_recovery_and_release_after_expiry():
    admin = _make_admin("rec_admin")
    cust = _make_customer("rec_cust")
    plan = _make_plan(code="rec_p", name="Rec P", credits=10)
    biz = _make_business(cust, "Rec Biz", question_count=1)
    sub = _assign_active_sub(cust, plan, actor=admin)

    run = create_monitoring_run(biz, triggered_by=cust, platforms=["openai", "gemini"])
    oa = run.executions.get(platform="openai")
    gm = run.executions.get(platform="gemini")

    # Simulate interrupted worker leaving terminal statuses with credit_status still 'reserved'
    ProviderExecution.objects.filter(pk=oa.pk).update(status=ProviderExecution.STATUS_SUCCESS)
    ProviderExecution.objects.filter(pk=gm.pk).update(status=ProviderExecution.STATUS_TIMEOUT)
    # Mark balance period already expired -> Gemini release must go to expired_credits, NOT available!
    CreditBalance.objects.filter(subscription=sub).update(is_expired=True)

    summary = recover_abandoned_credit_reservations(run)
    assert summary == {"committed": 1, "released": 1}
    bal = CreditBalance.objects.get(subscription=sub)
    assert bal.consumed_credits == Decimal("2.00")
    assert bal.expired_credits == Decimal("1.00")
    assert bal.reserved_credits == Decimal("0.00")
    assert bal.available_credits == Decimal("7.00")  # NOT rolled back into available


@pytest.mark.django_db
def test_rate_change_preserves_historical_execution_rate():
    admin = _make_admin("rate_admin")
    cust = _make_customer("rate_cust")
    plan = _make_plan(code="rate_p", name="Rate P", credits=20)
    biz = _make_business(cust, "Rate Biz", question_count=1)
    _assign_active_sub(cust, plan, actor=admin)

    r1 = create_monitoring_run(biz, triggered_by=cust, platforms=["openai"])
    run_monitoring_synchronously(r1, provider_mode="mock")
    ex1 = r1.executions.get(platform="openai")
    assert ex1.credit_rate_snapshot == Decimal("2.00")

    # Create newer higher rate effective today
    ProviderCreditRate.objects.create(
        provider="openai",
        model="gpt-4o-mini-mock",
        operation_type=ProviderCreditRate.OP_ANSWER,
        search_mode=ProviderCreditRate.SEARCH_ENABLED,
        version_label="v2-test-higher",
        credits_per_unit=Decimal("5.00"),
        effective_from=timezone.localdate(),
        is_active=True,
    )

    r2 = create_monitoring_run(biz, triggered_by=cust, platforms=["openai"])
    run_monitoring_synchronously(r2, provider_mode="mock")
    ex1.refresh_from_db()
    ex2 = r2.executions.get(platform="openai")
    assert ex1.credit_rate_snapshot == Decimal("2.00")
    assert ex1.credits_consumed == Decimal("2.00")
    assert ex2.credit_rate_snapshot == Decimal("5.00")
    assert ex2.credits_consumed == Decimal("5.00")


@pytest.mark.django_db
def test_manual_topup_immutable_ledger_and_tenant_privacy():
    admin = _make_admin("top_admin")
    cust_a = _make_customer("top_a")
    cust_b = _make_customer("top_b")
    plan = _make_plan(code="top_p", name="Top P", credits=10)
    biz_a = _make_business(cust_a, "Top Biz A", question_count=1)
    sub_a = _assign_active_sub(cust_a, plan, actor=admin)

    # Cross-customer adjustment rejected
    with pytest.raises(ValueError):
        admin_grant_or_adjust_credits(
            customer=cust_b,
            subscription=sub_a,
            credit_amount=Decimal("5.00"),
            transaction_type=CreditTransaction.TX_BONUS_GRANT,
            reason="Invalid cross-tenant",
            actor=admin,
        )

    # Negative resulting balance rejected
    with pytest.raises(ValueError):
        admin_grant_or_adjust_credits(
            customer=cust_a,
            subscription=sub_a,
            credit_amount=Decimal("-50.00"),
            transaction_type=CreditTransaction.TX_CORRECTION,
            reason="Too negative",
            actor=admin,
        )

    tx = admin_grant_or_adjust_credits(
        customer=cust_a,
        subscription=sub_a,
        credit_amount=Decimal("15.00"),
        transaction_type=CreditTransaction.TX_BONUS_GRANT,
        reason="Manual goodwill grant ref #999",
        actor=admin,
    )
    assert tx.resulting_balance == Decimal("25.00")
    assert AdminAuditLog.objects.filter(action="credits.bonus_grant", target_type="CreditBalance").exists()

    # Ledger immutability check
    tx.reason = "Tampered"
    with pytest.raises(ValueError, match="immutable"):
        tx.save()

    # Customer isolation & ZERO internal USD/INR costs leaked on Customer pages
    r = create_monitoring_run(biz_a, triggered_by=cust_a, platforms=["openai"])
    run_monitoring_synchronously(r, provider_mode="mock")

    client_b = Client()
    client_b.force_login(cust_b)
    resp_b = client_b.get(reverse("accounts:ai_credits"))
    assert resp_b.status_code == 200
    assert "Manual goodwill grant ref #999" not in resp_b.content.decode()
    assert client_b.get(reverse("admin_portal:ai_credits")).status_code == 403

    client_a = Client()
    client_a.force_login(cust_a)
    for url in (
        reverse("accounts:ai_credits"),
        reverse("dashboard:visibility", args=[biz_a.id]) + "?tab=schedule",
        reverse("monitoring:run_detail", kwargs={"business_id": biz_a.id, "run_id": r.id}),
    ):
        resp = client_a.get(url)
        assert resp.status_code == 200
        body = resp.content.decode()
        assert "cost_usd" not in body
        assert "&#8377;" not in body
        assert "Estimated Platform Usage Cost" not in body
        assert "USD)" not in body
    # Legacy ai_usage redirects to consolidated ai_credits
    assert client_a.get(reverse("accounts:ai_usage")).url == reverse("accounts:ai_credits")


@pytest.mark.django_db
def test_non_monitoring_question_gen_does_not_deduct_answer_credits():
    admin = _make_admin("qg_admin")
    cust = _make_customer("qg_cust")
    plan = _make_plan(code="qg_p", name="QG P", credits=10, qgen_limit=1)
    biz = _make_business(cust, "QG Biz", question_count=1)
    sub = _assign_active_sub(cust, plan, actor=admin)

    check_can_generate_ai_questions(biz)
    log = record_non_monitoring_ai_usage(
        business=biz,
        platform="openai",
        model="gpt-4o-mini-mock",
        operation_type="question_generation",
        status=ProviderExecution.STATUS_SUCCESS,
        usage_info=UsageInfo(input_tokens=100, output_tokens=200, total_tokens=300),
    )
    assert log.execution_id is None
    assert log.error_category == "question_generation"
    # Answer credits remain completely untouched!
    bal = CreditBalance.objects.get(subscription=sub)
    assert bal.available_credits == Decimal("10.00")
    assert bal.consumed_credits == Decimal("0.00")

    # Second AI question gen blocked by monthly_ai_question_gen_limit=1
    from apps.accounts.plans import PlanLimitError

    with pytest.raises(PlanLimitError):
        check_can_generate_ai_questions(biz)


@pytest.mark.django_db(transaction=True)
def test_concurrent_credit_reservations_cannot_oversubscribe():
    admin = _make_admin("conc_admin")
    cust = _make_customer("conc_cust")
    plan = _make_plan(code="conc_p", name="Conc P", credits=2)
    biz = _make_business(cust, "Conc Biz", question_count=1)
    sub = _assign_active_sub(cust, plan, actor=admin)

    def attempt(_):
        close_old_connections()
        try:
            create_monitoring_run(biz, triggered_by=cust, platforms=["openai"])
            return "ok"
        except InsufficientCreditsError:
            return "insufficient"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, range(2)))
    from django.db import connections
    connections.close_all()

    assert results.count("ok") == 1
    assert results.count("insufficient") == 1
    bal = CreditBalance.objects.get(subscription=sub)
    assert bal.available_credits == Decimal("0.00")
    assert bal.reserved_credits == Decimal("2.00")


@pytest.mark.django_db
def test_placeholder_rates_and_any_fallback_blocked_in_live_mode():
    admin = _make_admin("live_blk_admin")
    cust = _make_customer("live_blk_cust")
    plan = _make_plan(code="live_blk_p", name="Live Blk P", credits=20)
    biz = _make_business(cust, "Live Blk Biz", question_count=1)
    _assign_active_sub(cust, plan, actor=admin)

    # Seeded v1-sample rate for openai/gpt-4o-mini has is_placeholder=True -> MUST block in live mode!
    with pytest.raises(CreditConfigurationError, match="placeholder"):
        resolve_credit_rate(
            "openai",
            "gpt-4o-mini",
            search_mode=ProviderCreditRate.SEARCH_ENABLED,
            effective_mode="live",
        )

    est = estimate_run_credits(biz, ["openai", "gemini"], 1, effective_mode="live")
    assert est["sufficient"] is False
    assert len(est["missing_rates"]) == 2

    # search_mode="any" commercial rate MUST NOT bypass exact search_mode requirement in live mode
    ProviderCreditRate.objects.create(
        provider="openai",
        model="gpt-4o-mini",
        operation_type=ProviderCreditRate.OP_ANSWER,
        search_mode=ProviderCreditRate.SEARCH_ANY,
        version_label="v2-any-commercial",
        credits_per_unit=Decimal("3.00"),
        effective_from=timezone.localdate(),
        is_active=True,
        is_placeholder=False,
    )
    with pytest.raises(CreditConfigurationError, match="placeholder"):
        resolve_credit_rate(
            "openai",
            "gpt-4o-mini",
            search_mode=ProviderCreditRate.SEARCH_ENABLED,
            effective_mode="live",
        )

    # Exact commercial (is_placeholder=False) rate supersedes placeholder & authorizes live mode
    comm = ProviderCreditRate.objects.create(
        provider="openai",
        model="gpt-4o-mini",
        operation_type=ProviderCreditRate.OP_ANSWER,
        search_mode=ProviderCreditRate.SEARCH_ENABLED,
        version_label="v2-exact-commercial",
        credits_per_unit=Decimal("2.50"),
        effective_from=timezone.localdate(),
        is_active=True,
        is_placeholder=False,
    )
    assert resolve_credit_rate("openai", "gpt-4o-mini", search_mode=ProviderCreditRate.SEARCH_ENABLED, effective_mode="live").id == comm.id

    cov = {f"{r['provider']}:{r['search_mode']}": r["status"] for r in get_model_credit_rate_coverage()}
    assert cov["openai:search_enabled"] == "commercial"
    assert cov["gemini:search_enabled"] == "placeholder"

    # Admin rates page renders coverage table cleanly
    c = Client()
    c.force_login(admin)
    resp = c.get(reverse("admin_portal:ai_credits_rates"))
    assert resp.status_code == 200
    assert "Commercial Rate Coverage" in resp.content.decode()


@pytest.mark.django_db
def test_credit_transaction_full_immutability_and_business_delete_set_null():
    from django.contrib import admin as dj_admin
    from django.test import RequestFactory

    admin = _make_admin("imm_admin")
    cust = _make_customer("imm_cust")
    plan = _make_plan(code="imm_p", name="Imm P", credits=20)
    biz = _make_business(cust, "Imm Biz", question_count=1)
    _assign_active_sub(cust, plan, actor=admin)

    run = create_monitoring_run(biz, triggered_by=cust, platforms=["openai"])
    run_monitoring_synchronously(run, provider_mode="mock")
    tx = CreditTransaction.objects.filter(business=biz).first()
    assert tx is not None

    # 1. Model save update blocked
    tx.reason = "Tamper"
    with pytest.raises(ValueError, match="immutable"):
        tx.save()

    # 2. Model delete blocked
    with pytest.raises(ValueError, match="immutable"):
        tx.delete()

    # 3. QuerySet bulk delete blocked
    with pytest.raises(ValueError, match="immutable"):
        CreditTransaction.objects.filter(pk=tx.pk).delete()

    # 4. QuerySet bulk update blocked on financial fields
    with pytest.raises(ValueError, match="immutable"):
        CreditTransaction.objects.filter(pk=tx.pk).update(credit_amount=Decimal("999.00"))

    # 5. Django Admin strictly read-only / no delete
    rf = RequestFactory()
    req = rf.get("/admin/")
    req.user = admin
    tx_admin = dj_admin.site._registry[CreditTransaction]
    bal_admin = dj_admin.site._registry[CreditBalance]
    rate_admin = dj_admin.site._registry[ProviderCreditRate]
    assert tx_admin.has_add_permission(req) is False
    assert tx_admin.has_change_permission(req, tx) is False
    assert tx_admin.has_delete_permission(req, tx) is False
    assert tx_admin.actions is None
    assert bal_admin.has_delete_permission(req) is False
    assert rate_admin.has_delete_permission(req) is False

    # 6. Deleting Business still works via SET_NULL while preserving immutable tx + name snapshot!
    biz_name = biz.name
    biz_tx_id = tx.id
    biz.delete()
    preserved = CreditTransaction.objects.get(pk=biz_tx_id)
    assert preserved.business_id is None
    assert preserved.business_name_snapshot == biz_name


@pytest.mark.django_db
def test_annual_slices_future_dated_renewal_overlapping_assign_and_reconciliation():
    admin = _make_admin("ann_admin")
    cust = _make_customer("ann_cust")
    plan = _make_plan(code="ann_p", name="Ann P", credits=100)
    today = timezone.localdate()

    # Annual sub 2026-12-22 .. 2027-12-22 yields EXACTLY 12 monthly slices (no 1-day 13th slice!)
    ann_sub = _assign_active_sub(cust, plan, start=date(2026, 12, 22), expiry=date(2027, 12, 22), actor=admin)
    slices = set()
    d = date(2026, 12, 22)
    while d <= date(2027, 12, 22):
        slices.add(current_sub_credit_period(ann_sub, d))
        d += timedelta(days=1)
    assert len(slices) == 12
    assert (date(2027, 12, 22), date(2027, 12, 22)) not in slices

    # Consume 10 cr on a fresh business under overlapping re-assignment -> no double-dip!
    cust2 = _make_customer("ovl_cust")
    plan_small = _make_plan(code="ovl_p", name="Ovl P", credits=10)
    biz2 = _make_business(cust2, "Ovl Biz", question_count=2)
    sub1 = _assign_active_sub(cust2, plan_small, start=today, expiry=today + timedelta(days=29), actor=admin)
    r = create_monitoring_run(biz2, triggered_by=cust2, platforms=["openai"])
    run_monitoring_synchronously(r, provider_mode="mock")  # consumes 4 cr

    # Direct re-assign (ACTION_ASSIGNED) in overlapping period subtracts 4 cr consumed!
    sub2 = _assign_active_sub(cust2, plan_small, start=today, expiry=today + timedelta(days=29), actor=admin)
    bal2 = CreditBalance.objects.get(subscription=sub2)
    assert bal2.granted_credits == Decimal("6.00")
    assert bal2.available_credits == Decimal("6.00")

    # Future-dated renewal receives ZERO credits prematurely!
    future_sub = change_subscription_plan(
        current_subscription=sub2,
        new_plan=plan_small,
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=plan_small.monthly_price,
        start_date=today + timedelta(days=30),
        expiry_date=today + timedelta(days=59),
        payment_status=CustomerSubscription.PAY_PENDING,
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        actor=admin,
    )
    assert CreditBalance.objects.filter(subscription=future_sub).count() == 0

    # Full read-only ledger reconciliation invariant passes cleanly
    rec = reconcile_credit_ledger()
    assert rec["ok"] is True, rec["issues"]

