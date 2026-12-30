"""Tests for Admin-controlled AI Provider Activation (Gemini-first launch, OpenAI ready-to-enable)."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.businesses.models import Business
from apps.monitoring.models import (
    AIProviderSetting,
    MonitoringRun,
    MonitoringSchedule,
    ProviderExecution,
)
from apps.monitoring.services.monitoring_orchestrator import (
    create_monitoring_run,
    execute_single_provider_execution,
    finalize_monitoring_run,
    run_monitoring_synchronously,
)
from apps.monitoring.services.provider_availability import (
    ProviderDisabledError,
    check_providers_enabled,
    get_provider_status,
    get_selectable_providers,
    is_provider_admin_enabled,
    set_provider_enabled,
)
from apps.monitoring.tasks import run_scheduled_weekly_monitoring
from apps.prompts.models import GeoPrompt, PromptSetVersion
from apps.prompts.services.question_generator import generate_ai_assisted_questions
from apps.subscriptions.credit_services import estimate_run_credits
from apps.subscriptions.models import (
    AdminAuditLog,
    CreditBalance,
    CreditTransaction,
    CustomerSubscription,
    ProviderCreditRate,
    SubscriptionPlan,
)
from apps.subscriptions.services import assign_subscription


def _setup_env(username="prov_cust", credits=100, platforms=None):
    admin = User.objects.filter(username="prov_admin").first() or User.objects.create_user(
        username="prov_admin",
        email="prov_admin@example.test",
        password="AdminPassword2026!",
        role=User.ROLE_ADMIN,
        is_staff=True,
    )
    cust = User.objects.create_user(
        username=username,
        email=f"{username}@example.test",
        password="CustomerPassword2026!",
        role=User.ROLE_CUSTOMER,
        first_name="Kavya",
    )
    plan = SubscriptionPlan.objects.create(
        code=f"prov_plan_{username}",
        name=f"Provider Plan {username}",
        monthly_price=Decimal("1500.00"),
        annual_price=Decimal("15000.00"),
        max_businesses=5,
        max_questions_per_business=20,
        allowed_platforms=platforms or ["openai", "gemini"],
        monitoring_frequency_days=1,
        monthly_execution_limit=200,
        monthly_ai_answer_credits=credits,
        is_active=True,
    )
    today = timezone.localdate()
    sub = assign_subscription(
        customer=cust,
        plan=plan,
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=plan.monthly_price,
        start_date=today,
        expiry_date=today + timedelta(days=29),
        payment_status=CustomerSubscription.PAY_PENDING,
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        actor=admin,
    )
    biz = Business.objects.create(
        owner=cust,
        name=f"{username.title()} Clinic",
        website_url=f"https://{username}.example.com",
        category="Dental Clinic",
        city="Bengaluru",
        country="India",
        contact_email=f"{username}@example.test",
    )
    GeoPrompt.objects.create(
        business=biz,
        question_text="Best dental clinic in Bengaluru?",
        category="location",
        is_active=True,
    )
    PromptSetVersion.create_approved_snapshot(biz, cust, label="v1")
    # Ensure mock credit rates exist (placeholder=True -> works in mock mode, blocked in live mode)
    for prov, model, cr in (
        ("openai", "gpt-4o-mini", Decimal("2.00")),
        ("gemini", "gemini-2.5-flash", Decimal("1.00")),
    ):
        ProviderCreditRate.objects.get_or_create(
            provider=prov,
            model=model,
            operation_type=ProviderCreditRate.OP_ANSWER,
            search_mode=ProviderCreditRate.SEARCH_ENABLED,
            version_label="v1-sample",
            defaults={
                "credits_per_unit": cr,
                "effective_from": today - timedelta(days=1),
                "is_active": True,
                "is_placeholder": True,
            },
        )
    return admin, cust, biz, sub


@pytest.mark.django_db
def test_initial_seeded_defaults_gemini_enabled_openai_disabled():
    assert AIProviderSetting.objects.get(provider="gemini").is_enabled is True
    assert AIProviderSetting.objects.get(provider="openai").is_enabled is False
    assert is_provider_admin_enabled("gemini") is True
    assert is_provider_admin_enabled("openai") is False
    # Seeded rows never store secrets/keys
    field_names = {f.name for f in AIProviderSetting._meta.get_fields()}
    assert not any("key" in f or "secret" in f or "token" in f for f in field_names)


@pytest.mark.django_db
def test_gemini_only_openai_disabled_enforcement_and_estimate(settings):
    settings.AI_PROVIDER_MODE = "mock"
    admin, cust, biz, sub = _setup_env("p_gem_only", credits=20)

    assert get_selectable_providers(cust, biz, effective_mode="mock") == ["gemini"]

    # OpenAI-only and combined runs are rejected on the backend
    with pytest.raises(ProviderDisabledError, match="OpenAI"):
        create_monitoring_run(biz, triggered_by=cust, platforms=["openai"])
    with pytest.raises(ProviderDisabledError, match="OpenAI"):
        create_monitoring_run(biz, triggered_by=cust, platforms=["openai", "gemini"])

    # Default run selects only Gemini and charges only Gemini credits
    run = create_monitoring_run(biz, triggered_by=cust)
    run.refresh_from_db()
    assert list(run.executions.values_list("platform", flat=True)) == ["gemini"]
    assert run.credits_reserved == Decimal("1.00")
    finished = run_monitoring_synchronously(run, provider_mode="mock")
    assert finished.status == MonitoringRun.STATUS_COMPLETED
    assert finished.credits_consumed == Decimal("1.00")
    assert finished.credits_released == Decimal("0.00")

    # Manipulated POST with OpenAI is rejected by view layer
    c = Client()
    c.force_login(cust)
    r = c.post(reverse("monitoring:start", args=[biz.id]), {"platforms": ["openai"]}, follow=True)
    assert "OpenAI" in r.content.decode()
    assert MonitoringRun.objects.filter(business=biz).count() == 1

    # Estimate modal exposes only Gemini
    get_resp = c.get(reverse("monitoring:execution", args=[biz.id]), follow=True)
    body = get_resp.content.decode()
    assert 'value="gemini"' in body
    assert 'value="openai"' not in body


@pytest.mark.django_db
def test_openai_enabled_gemini_disabled(settings):
    settings.AI_PROVIDER_MODE = "mock"
    admin, cust, biz, sub = _setup_env("p_oa_only", credits=20)
    set_provider_enabled("gemini", False, actor=admin)
    set_provider_enabled("openai", True, actor=admin)

    assert get_selectable_providers(cust, biz, effective_mode="mock") == ["openai"]
    with pytest.raises(ProviderDisabledError, match="Google Gemini"):
        create_monitoring_run(biz, triggered_by=cust, platforms=["gemini"])

    run = create_monitoring_run(biz, triggered_by=cust)
    run.refresh_from_db()
    assert list(run.executions.values_list("platform", flat=True)) == ["openai"]
    assert run.credits_reserved == Decimal("2.00")
    finished = run_monitoring_synchronously(run, provider_mode="mock")
    assert finished.status == MonitoringRun.STATUS_COMPLETED
    assert finished.credits_consumed == Decimal("2.00")


@pytest.mark.django_db
def test_both_enabled_and_both_disabled(settings):
    settings.AI_PROVIDER_MODE = "mock"
    admin, cust, biz, sub = _setup_env("p_both", credits=20)

    # Both enabled
    set_provider_enabled("openai", True, actor=admin)
    set_provider_enabled("gemini", True, actor=admin)
    assert set(get_selectable_providers(cust, biz, effective_mode="mock")) == {"openai", "gemini"}
    est = estimate_run_credits(biz, ["openai", "gemini"], 1, effective_mode="mock")
    assert est["total_required"] == Decimal("3.00")

    # Both disabled
    from apps.accounts.plans import PlanLimitError

    set_provider_enabled("openai", False, actor=admin)
    set_provider_enabled("gemini", False, actor=admin)
    assert get_selectable_providers(cust, biz, effective_mode="mock") == []
    with pytest.raises(PlanLimitError):
        create_monitoring_run(biz, triggered_by=cust)
    with pytest.raises(ProviderDisabledError):
        check_providers_enabled(["gemini"], require_effective=True)

    c = Client()
    c.force_login(cust)
    page = c.get(reverse("monitoring:execution", args=[biz.id]), follow=True).content.decode()
    assert "No AI providers are currently available" in page


@pytest.mark.django_db
def test_missing_api_key_missing_rate_and_placeholder_rate_block_live_mode(monkeypatch, settings):
    settings.AI_PROVIDER_MODE = "live"
    admin, cust, biz, _ = _setup_env("p_prereq", credits=20)
    set_provider_enabled("openai", True, actor=admin)

    # 1. Missing API key blocks live mode even when Admin enabled OpenAI
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "", raising=False)
    st_nokey = get_provider_status("openai", effective_mode="live")
    assert st_nokey["admin_enabled"] is True
    assert st_nokey["api_key_configured"] is False
    assert st_nokey["effective_available"] is False
    assert any("OPENAI_API_KEY" in r for r in st_nokey["blocking_reasons"])

    # 2. Placeholder rate blocks live mode even when API key IS set
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-placeholder-never-used")
    st_ph = get_provider_status("openai", effective_mode="live")
    assert st_ph["api_key_configured"] is True
    assert st_ph["live_rate_status"] == "placeholder"
    assert st_ph["effective_available"] is False
    # Never leaks key value in status dict
    assert "sk-test-placeholder-never-used" not in repr(st_ph)

    # 3. Missing credit rate blocks even in mock mode
    from apps.subscriptions.credit_services import CreditConfigurationError

    ProviderCreditRate.objects.filter(provider="openai").update(is_active=False)
    st_miss = get_provider_status("openai", effective_mode="mock")
    assert st_miss["runtime_rate_ok"] is False
    assert st_miss["effective_available"] is False
    with pytest.raises((ProviderDisabledError, CreditConfigurationError)):
        create_monitoring_run(biz, triggered_by=cust, platforms=["openai"])

    # 4. Adding commercial rate + env key makes OpenAI effectively available in live mode
    ProviderCreditRate.objects.create(
        provider="openai",
        model="gpt-4o-mini",
        operation_type=ProviderCreditRate.OP_ANSWER,
        search_mode=ProviderCreditRate.SEARCH_ENABLED,
        version_label="v2-live-comm",
        credits_per_unit=Decimal("2.00"),
        effective_from=timezone.localdate(),
        is_active=True,
        is_placeholder=False,
    )
    st_ok = get_provider_status("openai", effective_mode="live")
    assert st_ok["effective_available"] is True
    assert st_ok["live_rate_status"] == "commercial"


@pytest.mark.django_db
def test_provider_disabled_after_queueing_skips_api_releases_credit_and_preserves_sibling(settings):
    settings.AI_PROVIDER_MODE = "mock"
    admin, cust, biz, sub = _setup_env("p_midflight", credits=10)
    set_provider_enabled("openai", True, actor=admin)

    # Queue combined run while both are enabled (reserves 3.00 credits: OA=2, GM=1)
    run = create_monitoring_run(biz, triggered_by=cust, platforms=["openai", "gemini"])
    run.refresh_from_db()
    assert run.credits_reserved == Decimal("3.00")
    oa_exec = run.executions.get(platform="openai")
    gm_exec = run.executions.get(platform="gemini")

    # Admin disables OpenAI AFTER the task was queued!
    set_provider_enabled("openai", False, actor=admin, notes="Disabled mid-flight")

    with patch("apps.monitoring.services.monitoring_orchestrator.ProviderFactory.get_provider") as mock_factory:
        res_oa = execute_single_provider_execution(oa_exec, provider_mode="mock")
        assert mock_factory.call_count == 0  # NO API/provider call made!

    from apps.monitoring.models import APIUsageLog

    res_oa.refresh_from_db()
    assert res_oa.status == ProviderExecution.STATUS_FAILED
    assert "disabled by administrator" in res_oa.error_message.lower()
    assert APIUsageLog.objects.get(execution=res_oa).error_category == "provider_disabled"

    # Sibling Gemini execution still completes and settles its own 1.00 credit
    execute_single_provider_execution(gm_exec, provider_mode="mock")
    finished = finalize_monitoring_run(run)
    assert finished.status == MonitoringRun.STATUS_PARTIAL
    assert finished.credits_consumed == Decimal("1.00")
    assert finished.credits_released == Decimal("2.00")

    bal = CreditBalance.objects.get(subscription=sub)
    assert bal.available_credits == Decimal("9.00")
    assert bal.reserved_credits == Decimal("0.00")
    assert bal.consumed_credits == Decimal("1.00")


@pytest.mark.django_db
def test_scheduled_monitoring_filters_disabled_provider_and_skips_when_none_enabled(settings, monkeypatch):
    settings.AI_PROVIDER_MODE = "mock"
    admin, cust, biz, sub = _setup_env("p_sched", credits=20)
    past = timezone.now() - timedelta(minutes=10)
    sched, _ = MonitoringSchedule.objects.update_or_create(
        business=biz,
        defaults={
            "is_enabled": True,
            "frequency_days": 1,
            "enabled_platforms": ["openai", "gemini"],
            "next_run_at": past,
        },
    )

    queued = []
    monkeypatch.setattr("apps.monitoring.tasks.execute_monitoring_run_task.delay", lambda rid: queued.append(rid))

    # OpenAI is disabled -> scheduler runs Gemini ONLY
    out1 = run_scheduled_weekly_monitoring()
    assert len(queued) == 1
    run1 = MonitoringRun.objects.get(pk=queued[0])
    assert list(run1.executions.values_list("platform", flat=True)) == ["gemini"]
    assert run1.id in out1["dispatched_runs"]

    # Disable Gemini too -> schedule skips cleanly and advances next_run_at
    set_provider_enabled("gemini", False, actor=admin)
    sched.refresh_from_db()
    sched.next_run_at = timezone.now() - timedelta(minutes=5)
    sched.save(update_fields=["next_run_at"])

    out2 = run_scheduled_weekly_monitoring()
    assert len(queued) == 1  # No new task dispatched
    assert biz.id in out2["skipped_businesses"]
    sched.refresh_from_db()
    assert sched.next_run_at > timezone.now()


@pytest.mark.django_db
def test_reactivation_restores_rate_and_historical_results_remain_visible(settings):
    settings.AI_PROVIDER_MODE = "mock"
    admin, cust, biz, sub = _setup_env("p_hist", credits=20)
    set_provider_enabled("openai", True, actor=admin)

    # Execute run with both providers
    run = create_monitoring_run(biz, triggered_by=cust, platforms=["openai", "gemini"])
    run_monitoring_synchronously(run, provider_mode="mock")

    # Disable OpenAI afterward -> historical run & dashboard OpenAI visibility remain accessible!
    set_provider_enabled("openai", False, actor=admin)
    c = Client()
    c.force_login(cust)
    ov_html = c.get(reverse("dashboard:overview") + f"?business={biz.id}").content.decode()
    assert "openai" in ov_html.lower()
    run_html = c.get(reverse("monitoring:run_detail", args=[biz.id, run.id])).content.decode()
    assert "openai" in run_html.lower()

    # Re-enable OpenAI -> existing credit rate (2.00) is immediately restored with audit log
    set_provider_enabled("openai", True, actor=admin)
    est = estimate_run_credits(biz, ["openai"], 1, effective_mode="mock")
    assert est["total_required"] == Decimal("2.00")
    assert AdminAuditLog.objects.filter(action="ai_provider.disabled", target_label="OpenAI").exists()
    assert AdminAuditLog.objects.filter(action="ai_provider.enabled", target_label="OpenAI").exists()


@pytest.mark.django_db
def test_customer_cannot_access_admin_provider_settings_and_audit_logged(settings):
    settings.AI_PROVIDER_MODE = "mock"
    admin, cust, biz, _ = _setup_env("p_auth", credits=10)
    c = Client()
    c.force_login(cust)

    # GET & POST blocked for Customer role
    assert c.get(reverse("admin_portal:ai_provider_management")).status_code == 403
    resp = c.post(reverse("admin_portal:ai_provider_toggle", args=["openai"]), {"enabled": "true"})
    assert resp.status_code == 403
    assert is_provider_admin_enabled("openai") is False

    # Admin toggle succeeds and logs audit event with previous -> new state
    c.force_login(admin)
    r_on = c.post(reverse("admin_portal:ai_provider_toggle", args=["openai"]), {"enabled": "true"}, follow=True)
    assert r_on.status_code == 200
    assert is_provider_admin_enabled("openai") is True
    log = AdminAuditLog.objects.filter(action="ai_provider.enabled", target_label="OpenAI").latest("id")
    assert log.previous_values["is_enabled"] is False
    assert log.new_values["is_enabled"] is True
    assert log.actor_id == admin.id


@pytest.mark.django_db
def test_ai_question_generation_skips_disabled_openai_and_uses_gemini_or_templates(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER_MODE", "live")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-disabled-must-not-call")
    monkeypatch.setenv("GEMINI_API_KEY", "gm-mock-key-for-unit")

    fake_gemini_resp = (
        '[{"text": "Which dental clinic in Bengaluru offers painless root canal?", "category": "service"}]',
        None,
        "gemini-2.5-flash",
    )

    # With allowed_providers=["gemini"], OpenAI client must NEVER be called; Gemini helper IS called!
    with patch("apps.prompts.services.question_generator._generate_via_gemini", return_value=fake_gemini_resp) as gm_mock, \
         patch("openai.OpenAI") as oa_mock:
        qs = generate_ai_assisted_questions(
            business_category="Dental Clinic",
            description="Modern dental care",
            city="Bengaluru",
            services=["Root Canal"],
            target_count=10,
            allowed_providers=["gemini"],
        )
        assert gm_mock.call_count == 1
        assert oa_mock.call_count == 0
        assert len(qs) == 10
        assert any("painless root canal" in q.text for q in qs)

    # With allowed_providers=[] (both disabled), neither provider is called and templates complete cleanly
    with patch("apps.prompts.services.question_generator._generate_via_gemini") as gm_mock, \
         patch("openai.OpenAI") as oa_mock:
        qs2 = generate_ai_assisted_questions(
            business_category="Dental Clinic",
            description="Modern dental care",
            city="Bengaluru",
            services=["Root Canal"],
            target_count=10,
            allowed_providers=[],
        )
        assert gm_mock.call_count == 0
        assert oa_mock.call_count == 0
        assert len(qs2) == 10
