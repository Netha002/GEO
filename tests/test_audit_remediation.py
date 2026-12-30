"""Regression tests verifying every Critical, High, and Medium finding from the Final Independent Code Review."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.forms import CustomerProfileForm
from apps.accounts.models import AccessRequest, AccountActivationToken, CustomerProfile, User
from apps.google_integrations.models import (
    BusinessProfileLocationMapping,
    GoogleIntegrationConfig,
    GoogleOAuthConnection,
    SearchConsolePropertyMapping,
)
from apps.google_integrations.services.gbp_sync_service import (
    connect_business_gbp_location,
    sync_business_gbp,
)
from apps.google_integrations.services.gsc_sync_service import (
    connect_business_gsc_property,
    sync_business_gsc,
)
from apps.growth.models import GrowthTask
from apps.growth.services.ai_engine import call_gemini_with_context
from apps.monitoring.models import AIProviderSetting, MonitoringRun, MonitoringSchedule, ProviderExecution
from apps.monitoring.services.monitoring_orchestrator import (
    abort_unqueued_monitoring_run,
    create_monitoring_run,
    scheduled_occurrence_key,
)
from apps.reports.services.report_builder import build_monthly_report_payload
from apps.subscriptions.credit_services import (
    InsufficientCreditsError,
    ensure_period_credit_grant,
    release_execution_credits,
)
from apps.subscriptions.models import (
    CreditBalance,
    CustomerSubscription,
    ProviderCreditRate,
    SubscriptionPlan,
)
from apps.subscriptions.services import assign_subscription


def _setup_plan(user, *, historical=True, credits=50):
    AIProviderSetting.objects.update_or_create(provider="gemini", defaults={"is_enabled": True})
    AIProviderSetting.objects.update_or_create(provider="openai", defaults={"is_enabled": False})
    plan, _ = SubscriptionPlan.objects.get_or_create(
        code=f"audit_{int(historical)}",
        defaults={
            "name": f"Audit Plan {int(historical)}",
            "monthly_price": Decimal("1999.00"),
            "annual_price": Decimal("19990.00"),
            "max_businesses": 5,
            "max_questions_per_business": 25,
            "allowed_platforms": ["gemini"],
            "monitoring_frequency_days": 1,
            "monthly_execution_limit": 200,
            "monthly_ai_answer_credits": credits,
            "historical_data_access": historical,
            "competitor_analytics_enabled": True,
            "monthly_pdf_reports": True,
            "is_active": True,
        },
    )
    ProviderCreditRate.objects.update_or_create(
        provider="gemini",
        model="gemini-2.5-flash",
        operation_type=ProviderCreditRate.OP_ANSWER,
        search_mode=ProviderCreditRate.SEARCH_ENABLED,
        version_label="audit-v1",
        defaults={
            "credits_per_unit": Decimal("1.00"),
            "is_active": True,
            "effective_from": timezone.localdate() - timedelta(days=1),
        },
    )
    today = timezone.localdate()
    sub = assign_subscription(
        customer=user,
        plan=plan,
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("1999.00"),
        start_date=today,
        expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PAID,
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        initial_payment_amount=Decimal("1999.00"),
        initial_payment_received=True,
    )
    bal = ensure_period_credit_grant(sub, ref_date=today)
    return plan, sub, bal


@pytest.mark.django_db
def test_critical_gbp_and_gsc_readiness_gates_block_sync_and_mapping(client, customer_a, business_a):
    _setup_plan(customer_a)
    # Configure GBP disabled/unapproved and GSC disabled
    cfg, _ = GoogleIntegrationConfig.objects.update_or_create(
        pk=1,
        defaults={
            "gsc_enabled": False,
            "gbp_enabled": False,
            "gbp_approval_status": GoogleIntegrationConfig.APPROVAL_PENDING,
            "oauth_client_id": "dummy-id",
        },
    )
    cfg.set_client_secret("dummy-secret")
    cfg.save()

    gbp_conn = GoogleOAuthConnection.objects.create(
        customer=customer_a,
        service_type=GoogleOAuthConnection.SERVICE_GBP,
        status=GoogleOAuthConnection.STATUS_CONNECTED,
    )
    BusinessProfileLocationMapping.objects.create(
        business=business_a,
        connection=gbp_conn,
        account_name="accounts/123",
        location_name="locations/456",
        location_title="Stored Historical Location",
        is_active=True,
    )
    gsc_conn = GoogleOAuthConnection.objects.create(
        customer=customer_a,
        service_type=GoogleOAuthConnection.SERVICE_GSC,
        status=GoogleOAuthConnection.STATUS_CONNECTED,
    )
    SearchConsolePropertyMapping.objects.create(
        business=business_a,
        connection=gsc_conn,
        site_url=f"sc-domain:{business_a.normalized_domain}",
        is_active=True,
    )

    # Service-layer hard gates block outbound API calls even when mappings exist
    with pytest.raises(ValueError):
        sync_business_gbp(business_a)
    with pytest.raises(ValueError):
        connect_business_gbp_location(
            customer=customer_a, business=business_a, connection=gbp_conn,
            account_name="accounts/123", location_name="locations/456",
        )
    with pytest.raises(ValueError):
        sync_business_gsc(business_a)
    with pytest.raises(ValueError):
        connect_business_gsc_property(
            customer=customer_a, business=business_a, connection=gsc_conn,
            site_url=f"sc-domain:{business_a.normalized_domain}",
        )

    # View-layer blocks manual sync POST while preserving historical read-only dashboard view
    client.force_login(customer_a)
    gbp_dash = client.get(reverse("google_integrations:gbp_dashboard", args=[business_a.id]))
    assert gbp_dash.status_code == 200
    assert "Stored Historical Location" in gbp_dash.content.decode()
    assert "Sync paused" in gbp_dash.content.decode()
    assert "Sync Now" not in gbp_dash.content.decode()

    post_gbp = client.post(reverse("google_integrations:gbp_sync", args=[business_a.id]), follow=True)
    assert "paused" in post_gbp.content.decode().lower()
    post_gsc = client.post(reverse("google_integrations:gsc_sync", args=[business_a.id]), follow=True)
    assert "paused" in post_gsc.content.decode().lower()


@pytest.mark.django_db
def test_critical_ambiguous_broker_timeout_does_not_abort_or_release_running_exec(customer_a, business_a):
    _, _, bal = _setup_plan(customer_a, credits=20)
    run = create_monitoring_run(business_a, triggered_by=customer_a, platforms=["gemini"])
    ex = run.executions.first()

    # Simulate worker claiming execution #1 before abort_unqueued_monitoring_run executes
    ProviderExecution.objects.filter(pk=ex.id).update(
        status=ProviderExecution.STATUS_RUNNING,
        attempt_count=1,
        locked_at=timezone.now(),
    )
    ex.refresh_from_db()
    assert release_execution_credits(ex, reason="Should be blocked") is False

    updated_run, was_aborted = abort_unqueued_monitoring_run(run, reason="Simulated socket timeout")
    assert was_aborted is False
    updated_run.refresh_from_db()
    assert updated_run.status == MonitoringRun.STATUS_PENDING
    bal.refresh_from_db()
    assert bal.reserved_credits == Decimal(str(run.planned_executions)) + Decimal("0.00")


@pytest.mark.django_db
@override_settings(PUBLIC_REGISTRATION_ENABLED=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_high_deferred_subscription_on_activation_and_expired_request_resend(client, admin_user):
    plan, _ = SubscriptionPlan.objects.get_or_create(
        code="defer_plan",
        defaults={
            "name": "Deferred Plan",
            "monthly_price": Decimal("1499.00"),
            "annual_price": Decimal("14990.00"),
            "max_businesses": 3,
            "max_questions_per_business": 20,
            "allowed_platforms": ["gemini"],
            "monitoring_frequency_days": 7,
            "monthly_execution_limit": 100,
            "monthly_ai_answer_credits": 40,
            "is_active": True,
        },
    )

    # Duplicate pending requests coalesce into 1 row
    for note in ("First note", "Updated note"):
        client.post(
            reverse("accounts:request_access"),
            {
                "full_name": "Arjun Das",
                "email": "arjun@example.com",
                "business_name": "Das Studio",
                "website_url": "https://dasstudio.example",
                "industry_category": "Design Agency",
                "city": "Mumbai",
                "country": "India",
                "notes": note,
                "company_website_confirm": "",
            },
        )
    assert AccessRequest.objects.filter(email="arjun@example.com").count() == 1
    req = AccessRequest.objects.get(email="arjun@example.com")
    assert req.notes == "Updated note"

    # Admin approves -> NO subscription or credit balance exists yet!
    client.force_login(admin_user)
    mail.outbox.clear()
    client.post(
        reverse("admin_portal:access_request_approve", args=[req.id]),
        {"plan_id": plan.id, "billing_cycle": "monthly"},
    )
    req.refresh_from_db()
    user = req.provisioned_user
    assert user.is_active is False
    assert CustomerSubscription.objects.filter(customer=user).count() == 0
    assert CreditBalance.objects.filter(customer=user).count() == 0

    # Expire token -> visiting sets status='expired' and Admin can resend without duplicate-email error
    tok = AccountActivationToken.objects.get(user=user)
    old_raw = next(l.strip() for l in mail.outbox[0].body.splitlines() if "/accounts/activate/" in l).rstrip("/").split("/")[-1]
    tok.expires_at = timezone.now() - timedelta(minutes=5)
    tok.save(update_fields=["expires_at"])

    client.logout()
    exp_resp = client.get(reverse("accounts:activate_account", args=[old_raw]))
    assert exp_resp.status_code == 400
    assert exp_resp["Referrer-Policy"] == "same-origin"
    assert exp_resp["Cache-Control"] == "no-store"
    req.refresh_from_db()
    assert req.status == AccessRequest.STATUS_EXPIRED

    client.force_login(admin_user)
    mail.outbox.clear()
    req_list_html = client.get(reverse("admin_portal:access_requests")).content.decode()
    assert "Resend New Link (Expired)" in req_list_html
    client.post(reverse("admin_portal:access_request_resend", args=[req.id]))
    assert len(mail.outbox) == 1
    new_raw = next(l.strip() for l in mail.outbox[0].body.splitlines() if "/accounts/activate/" in l).rstrip("/").split("/")[-1]

    # Customer activates -> NOW subscription starts and credits are granted!
    client.logout()
    act_resp = client.post(
        reverse("accounts:activate_account", args=[new_raw]),
        {"new_password1": "Str0ng!Pass2027", "new_password2": "Str0ng!Pass2027"},
    )
    assert act_resp.status_code == 302
    assert CustomerSubscription.objects.filter(customer=user, status=CustomerSubscription.STATUS_ACTIVE).count() == 1
    assert CreditBalance.objects.filter(customer=user, available_credits=Decimal("40.00")).count() == 1


@pytest.mark.django_db
@override_settings(AI_PROVIDER_MODE="mock")
def test_high_per_run_mock_provenance_persists_when_mode_switches_to_live(client, customer_a, business_a):
    _setup_plan(customer_a)
    run = create_monitoring_run(business_a, triggered_by=customer_a, platforms=["gemini"])
    assert run.is_mock is True

    # Even after switching platform to live mode, historical run retains its mock badge!
    with override_settings(AI_PROVIDER_MODE="live"):
        client.force_login(customer_a)
        ov_html = client.get(reverse("dashboard:overview")).content.decode()
        assert "Simulated / Mock Run" in ov_html
        rd_html = client.get(reverse("monitoring:run_detail", args=[business_a.id, run.id])).content.decode()
        assert "Simulated / Mock" in rd_html
        today = timezone.localdate()
        payload = build_monthly_report_payload(business_a, today.year, today.month)
        assert payload["is_mock_data"] is True


@pytest.mark.django_db
def test_high_timezone_validation_paused_sync_and_local_occurrence_key(client, customer_a, business_a):
    bad_form = CustomerProfileForm(data={"timezone_name": "IST"})
    assert bad_form.is_valid() is False
    assert "timezone_name" in bad_form.errors

    # Paused schedule also updates timezone when customer changes profile timezone
    sched = MonitoringSchedule.objects.create(
        business=business_a,
        is_enabled=False,
        frequency_days=7,
        preferred_weekday=0,
        preferred_local_hour=6,
        schedule_timezone="UTC",
        enabled_platforms=["gemini"],
    )
    client.force_login(customer_a)
    client.post(
        reverse("accounts:settings"),
        {
            "first_name": "A", "last_name": "B", "email": customer_a.email,
            "company_name": "X", "job_title": "", "phone_number": "",
            "timezone_name": "Australia/Sydney", "receive_monthly_reports": "on",
        },
    )
    sched.refresh_from_db()
    assert sched.schedule_timezone == "Australia/Sydney"

    # Monday 06:00 AEDT = Sunday 19:00 UTC -> local ISO week is 2026-W53 (NOT UTC 2026-W52!)
    occ_utc = datetime(2026, 12, 27, 19, 0, tzinfo=dt_timezone.utc)
    assert scheduled_occurrence_key(sched, occ_utc) == "2026-W53"


@pytest.mark.django_db
@override_settings(AI_PROVIDER_MODE="live", GEMINI_API_KEY="AIzaDummyKeyForPrecheckTest12345")
def test_high_growth_ai_checks_credits_before_calling_gemini(customer_a, business_a):
    _, sub, bal = _setup_plan(customer_a, credits=10)
    bal.available_credits = Decimal("0.00")
    bal.save(update_fields=["available_credits"])

    ProviderCreditRate.objects.update_or_create(
        provider="gemini",
        model="gemini-2.5-flash",
        operation_type=ProviderCreditRate.OP_GROWTH_ASSISTANT,
        search_mode=ProviderCreditRate.SEARCH_NON_SEARCH,
        version_label="audit-growth-v1",
        defaults={
            "credits_per_unit": Decimal("2.00"),
            "is_active": True,
            "effective_from": timezone.localdate() - timedelta(days=1),
        },
    )

    with patch("google.genai.Client") as mock_client:
        with pytest.raises(InsufficientCreditsError):
            call_gemini_with_context(
                business=business_a,
                actor=customer_a,
                system_instruction="Be helpful.",
                user_prompt="How can I improve?",
                context_data={"name": business_a.name},
                operation_type=ProviderCreditRate.OP_GROWTH_ASSISTANT,
            )
        assert mock_client.call_count == 0


@pytest.mark.django_db
def test_medium_settings_openai_hidden_competitors_run_param_and_progress_copy(client, customer_a, business_a):
    _setup_plan(customer_a, historical=False)
    client.force_login(customer_a)
    settings_html = client.get(reverse("accounts:settings")).content.decode()
    assert "OPENAI" not in settings_html
    assert "Google Gemini" in settings_html

    # Progress empty state uses updated Action Plan copy & shows baseline timing when task exists
    prog_empty = client.get(reverse("growth:progress", args=[business_a.id])).content.decode()
    assert "Action Plan" in prog_empty
    assert "My Tasks" not in prog_empty

    GrowthTask.objects.create(
        business=business_a,
        title="Legacy completed task",
        status=GrowthTask.STATUS_COMPLETED,
        completed_at=timezone.now(),
        baseline_snapshot={},
    )
    prog_html = client.get(reverse("growth:progress", args=[business_a.id])).content.decode()
    assert "No pre-work baseline recorded" in prog_html

    # ?run=<older_id> on competitors tab returns 403 for non-historical plan
    r1 = create_monitoring_run(business_a, triggered_by=customer_a, platforms=["gemini"])
    MonitoringRun.objects.filter(pk=r1.id).update(started_at=timezone.now() - timedelta(days=10))
    create_monitoring_run(business_a, triggered_by=customer_a, platforms=["gemini"])
    resp = client.get(f"{reverse('dashboard:visibility', args=[business_a.id])}?tab=competitors&run={r1.id}")
    assert resp.status_code == 403
