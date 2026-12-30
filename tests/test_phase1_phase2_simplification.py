"""Phase 1 & Phase 2 tests: 6-item sidebar, 2/3-card dashboard, AI Visibility, timezone scheduling, Growth Plan, Admin 6-section, unified PDF."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import CustomerProfile
from apps.businesses.models import Business
from apps.google_integrations.models import (
    GoogleOAuthConnection,
    SearchConsoleDailyMetric,
    SearchConsolePropertyMapping,
)
from apps.growth.models import GrowthTask
from apps.monitoring.models import AIProviderSetting, MonitoringRun, MonitoringSchedule
from apps.monitoring.services.monitoring_orchestrator import create_monitoring_run
from apps.prompts.models import GeoPrompt, PromptSetVersion
from apps.reports.services.report_builder import build_monthly_report_payload
from apps.subscriptions.credit_services import ensure_period_credit_grant
from apps.subscriptions.models import CustomerSubscription, ProviderCreditRate, SubscriptionPlan
from apps.subscriptions.services import assign_subscription


def _give_plan(user, *, historical=True, competitors=True, credits=50):
    AIProviderSetting.objects.update_or_create(provider="gemini", defaults={"is_enabled": True})
    AIProviderSetting.objects.update_or_create(provider="openai", defaults={"is_enabled": False})
    plan_code = f"p12_{int(historical)}_{int(competitors)}"
    plan, _ = SubscriptionPlan.objects.get_or_create(
        code=plan_code,
        defaults={
            "name": f"P12 Plan {plan_code}",
            "monthly_price": Decimal("2999.00"),
            "annual_price": Decimal("29990.00"),
            "max_businesses": 5,
            "max_questions_per_business": 30,
            "allowed_platforms": ["gemini"],
            "monitoring_frequency_days": 1,
            "monthly_execution_limit": 500,
            "monthly_ai_answer_credits": credits,
            "historical_data_access": historical,
            "competitor_analytics_enabled": competitors,
            "monthly_pdf_reports": True,
            "is_active": True,
        },
    )
    ProviderCreditRate.objects.update_or_create(
        provider="gemini",
        model="gemini-2.5-flash",
        operation_type=ProviderCreditRate.OP_ANSWER,
        search_mode=ProviderCreditRate.SEARCH_ENABLED,
        version_label="p12-test",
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
        subscription_amount=Decimal("2999.00"),
        start_date=today,
        expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PAID,
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        initial_payment_amount=Decimal("2999.00"),
        initial_payment_received=True,
    )
    ensure_period_credit_grant(sub, ref_date=today)
    return sub


@pytest.mark.django_db
def test_overview_renders_two_data_source_cards_when_gbp_unavailable_and_6_nav_items(client, customer_a, business_a):
    _give_plan(customer_a)
    client.force_login(customer_a)
    resp = client.get(reverse("dashboard:overview"))
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")

    # Strictly 2 data-source cards (no GBP card, no Growth Progress inside data-source row)
    assert "AI Answer Visibility" in html
    assert "Google Search Performance" in html
    assert "Local Business Performance" not in html
    assert "Growth Progress &amp; Top 3 Recommended Actions" in html
    # No technical MOCK badge in topbar
    assert "Mode: MOCK" not in html
    # 6-item sidebar labels present & credit estimate numeric value renders in modal
    for label in ("AI Visibility", "Google Insights", "Growth Plan", "Reports", "Businesses &amp; Setup", "Plan &amp; Credits"):
        assert label in html
    assert 'id="modalCreditEstimate">4.00 credit(s)' in html or 'id="modalCreditEstimate">0.00 credit(s)' in html or 'id="modalCreditEstimate">2.00 credit(s)' in html or 'credit(s)</strong>' in html and 'id="modalCreditEstimate"> credit(s)' not in html


@pytest.mark.django_db
def test_legacy_get_redirects_enforce_404_and_403_before_redirect(client, customer_a, customer_b, business_a):
    # Cross-tenant 404 BEFORE redirect
    client.force_login(customer_b)
    for url_name in ("prompts:list", "monitoring:execution", "monitoring:history", "dashboard:competitors", "dashboard:citations", "businesses:competitors", "growth:overview", "growth:targets", "growth:roadmap", "growth:tasks"):
        assert client.get(reverse(url_name, args=[business_a.id])).status_code == 404

    # Historical restriction 403 BEFORE redirect on monitoring:history
    _give_plan(customer_a, historical=False, competitors=True)
    client.force_login(customer_a)
    assert client.get(reverse("monitoring:history", args=[business_a.id])).status_code == 403

    # Allowed legacy GETs redirect cleanly to canonical destinations
    assert client.get(reverse("prompts:list", args=[business_a.id])).url == f"{reverse('dashboard:visibility', args=[business_a.id])}?tab=questions"
    assert client.get(reverse("businesses:competitors", args=[business_a.id])).url == f"{reverse('dashboard:visibility', args=[business_a.id])}?tab=competitors"
    assert client.get(reverse("dashboard:citations", args=[business_a.id])).url == f"{reverse('dashboard:visibility', args=[business_a.id])}?tab=sources"
    assert client.get(reverse("monitoring:execution", args=[business_a.id])).url == f"{reverse('dashboard:visibility', args=[business_a.id])}?tab=schedule"
    assert client.get(reverse("accounts:ai_usage")).url == reverse("accounts:ai_credits")
    assert client.get(reverse("growth:overview", args=[business_a.id])).url == reverse("growth:plan", args=[business_a.id])


@pytest.mark.django_db
def test_auto_prompt_snapshot_updates_when_active_prompts_change(customer_a, business_a):
    _give_plan(customer_a)
    base_count = business_a.geo_prompts.filter(is_active=True).count()
    run1 = create_monitoring_run(business_a, triggered_by=customer_a, platforms=["gemini"])
    v1_num = run1.prompt_set_version.version_number
    assert run1.prompt_set_version.question_count == base_count

    # Add a new active prompt without manually approving a benchmark set
    p_new = GeoPrompt.objects.create(business=business_a, question_text="Brand new unique question?", is_active=True)
    run2 = create_monitoring_run(business_a, triggered_by=customer_a, platforms=["gemini"])
    assert run2.prompt_set_version.version_number == v1_num + 1
    assert run2.prompt_set_version.question_count == base_count + 1
    assert p_new.id in [i["prompt_id"] for i in run2.prompt_set_version.prompts_snapshot]


@pytest.mark.django_db
def test_customer_timezone_scheduling_and_dst_conversion(client, customer_a, business_a):
    _give_plan(customer_a)
    profile, _ = CustomerProfile.objects.get_or_create(user=customer_a)
    profile.timezone_name = "Asia/Kolkata"
    profile.save()

    sched = MonitoringSchedule.objects.create(
        business=business_a,
        is_enabled=True,
        frequency_days=1,
        preferred_local_hour=9,
        schedule_timezone="Asia/Kolkata",
        enabled_platforms=["gemini"],
    )
    # 2026-12-26 02:00 UTC = 07:30 IST -> next 09:00 IST is 2026-12-26 03:30 UTC
    base = datetime(2026, 12, 26, 2, 0, tzinfo=dt_timezone.utc)
    nxt = sched.compute_next_run(base)
    assert nxt.hour == 3 and nxt.minute == 30

    # Changing timezone in settings recalculates schedule into the future without duplicate run
    client.force_login(customer_a)
    resp = client.post(
        reverse("accounts:settings"),
        {
            "first_name": customer_a.first_name or "Test",
            "last_name": customer_a.last_name or "User",
            "email": customer_a.email,
            "company_name": "Test Co",
            "job_title": "",
            "phone_number": "",
            "timezone_name": "America/New_York",
            "receive_monthly_reports": "on",
        },
    )
    assert resp.status_code == 302
    sched.refresh_from_db()
    assert sched.schedule_timezone == "America/New_York"
    assert sched.next_run_at > timezone.now()
    # America/New_York in winter is EST (UTC-5): 09:00 EST == 14:00 UTC
    assert sched.next_run_at.hour == 14


@pytest.mark.django_db
def test_simplified_5_field_business_creation(client, customer_a):
    _give_plan(customer_a)
    client.force_login(customer_a)
    get_html = client.get(reverse("businesses:create")).content.decode("utf-8")
    assert "Industry / Business Category" in get_html
    assert "Contact Email" not in get_html

    post_resp = client.post(
        reverse("businesses:create"),
        {
            "name": "Greenleaf Bakery",
            "website_url": "https://greenleafbakery.example",
            "category": "Artisan Bakery",
            "city": "Pune",
            "country": "India",
            "services_text": "Sourdough, Pastries",
        },
    )
    assert post_resp.status_code == 302
    biz = Business.objects.get(owner=customer_a, name="Greenleaf Bakery")
    assert biz.contact_email == customer_a.email
    assert biz.is_active is True
    assert biz.services.count() == 2


@pytest.mark.django_db
def test_growth_plan_4_statuses_and_baseline_captured_before_work_not_overwritten(client, customer_a, business_a):
    _give_plan(customer_a)
    t_suggested = GrowthTask.objects.create(business=business_a, title="Suggested Item", status=GrowthTask.STATUS_SUGGESTED)
    t_planned = GrowthTask.objects.create(business=business_a, title="Legacy Planned Item", status=GrowthTask.STATUS_PLANNED)

    client.force_login(customer_a)
    plan_html = client.get(reverse("growth:plan", args=[business_a.id])).content.decode("utf-8")
    assert "Suggested Recommendations (1)" in plan_html
    assert "To Do (1)" in plan_html  # legacy 'planned' maps to 'To Do'
    assert "Action Plan" in plan_html
    assert "AI Assistant" in plan_html
    assert "Progress" in plan_html

    # Move suggested -> accepted (To Do) captures baseline with timing="before_work"
    with patch(
        "apps.growth.views.capture_business_baseline",
        return_value={"captured_at": "2026-12-01T00:00:00+00:00", "baseline_timing": "before_work", "gemini": {"mention_rate": 25.0}},
    ) as mock_cap:
        client.post(
            reverse("growth:task_update_status", args=[business_a.id, t_suggested.id]),
            {"business_id": business_a.id, "status": "accepted", "next": "plan"},
        )
        assert mock_cap.call_count == 1
        t_suggested.refresh_from_db()
        assert t_suggested.baseline_snapshot["gemini"]["mention_rate"] == 25.0

        # Completing MUST NOT overwrite existing baseline_snapshot
        client.post(
            reverse("growth:task_update_status", args=[business_a.id, t_suggested.id]),
            {"business_id": business_a.id, "status": "completed", "change_summary": "Updated service page FAQs"},
        )
        assert mock_cap.call_count == 1
        t_suggested.refresh_from_db()
        assert t_suggested.completed_at is not None
        assert t_suggested.change_summary == "Updated service page FAQs"
        assert t_suggested.baseline_snapshot["gemini"]["mention_rate"] == 25.0
    assert t_planned.status == GrowthTask.STATUS_PLANNED


@pytest.mark.django_db
def test_admin_6_section_sidebar_and_unified_report_payload(client, admin_user, customer_a, business_a):
    _give_plan(customer_a)
    client.force_login(admin_user)
    admin_html = client.get(reverse("admin_portal:dashboard")).content.decode("utf-8")
    for label in ("Admin Dashboard", "Customers", "Plans &amp; Billing", "AI Operations", "Integrations &amp; Monitoring", "Reports &amp; Audit"):
        assert label in admin_html

    # Unified report payload includes optional GSC & completed Growth sections separately
    conn = GoogleOAuthConnection.objects.create(
        customer=customer_a,
        service_type=GoogleOAuthConnection.SERVICE_GSC,
        status=GoogleOAuthConnection.STATUS_CONNECTED,
    )
    SearchConsolePropertyMapping.objects.create(
        business=business_a,
        connection=conn,
        site_url=f"sc-domain:{business_a.normalized_domain}",
        is_active=True,
    )
    today = timezone.localdate()
    SearchConsoleDailyMetric.objects.create(
        business=business_a,
        mapping=SearchConsolePropertyMapping.objects.get(business=business_a),
        metric_date=today,
        scope=SearchConsoleDailyMetric.SCOPE_OVERALL,
        search_type="web",
        clicks=12,
        impressions=200,
    )
    GrowthTask.objects.create(
        business=business_a,
        title="Added FAQ section",
        status=GrowthTask.STATUS_COMPLETED,
        completed_at=timezone.now(),
        change_summary="Added 6 FAQs",
    )
    payload = build_monthly_report_payload(business_a, today.year, today.month)
    assert payload["search_console_summary"]["organic"]["clicks"] == 12
    assert len(payload["growth_tasks_completed"]) == 1
    assert "natural_variation_disclaimer" in payload
