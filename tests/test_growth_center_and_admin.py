"""Comprehensive tests for Unified Dashboard, GEO Growth Center, AI Assistant & Admin Google Integrations."""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from apps.google_integrations.models import (
    BusinessProfileDailyMetric,
    BusinessProfileLocationMapping,
    GoogleIntegrationConfig,
    GoogleOAuthConnection,
    SearchConsoleDailyMetric,
    SearchConsoleDimensionRow,
    SearchConsolePropertyMapping,
)
from apps.growth.models import (
    GrowthAssistantMessage,
    GrowthRoadmap,
    GrowthTarget,
    GrowthTask,
    TaskContentDraft,
)
from apps.monitoring.models import (
    AIResponse,
    BrandMention,
    MonitoringRun,
    ProviderExecution,
    WeeklyMetric,
)
from apps.subscriptions.models import AdminAuditLog

User = get_user_model()


def _seed_gemini_run(business, *, mentioned=False, days_ago=0, prompt_obj=None):
    run_dt = timezone.now() - timedelta(days=days_ago)
    run = MonitoringRun.objects.create(
        business=business,
        status=MonitoringRun.STATUS_COMPLETED,
        planned_executions=1,
        completed_executions=1,
        started_at=run_dt,
        completed_at=run_dt,
    )
    prompt = prompt_obj or business.geo_prompts.first()
    ex = ProviderExecution.objects.create(
        monitoring_run=run,
        prompt=prompt,
        prompt_text_snapshot=prompt.question_text,
        prompt_category_snapshot=prompt.category,
        platform="gemini",
        model_identifier="gemini-2.5-flash-mock",
        status=ProviderExecution.STATUS_SUCCESS,
        search_executed=True,
        executed_at=run_dt,
    )
    resp = AIResponse.objects.create(execution=ex, answer_text="Sample answer", is_mock=True)
    if mentioned:
        BrandMention.objects.create(
            ai_response=resp,
            monitoring_run=run,
            prompt=prompt,
            platform="gemini",
            entity_type=BrandMention.ENTITY_BUSINESS,
            business=business,
            brand_name=business.name,
            sentiment=BrandMention.SENTIMENT_RECOMMENDED,
            is_recommended=True,
            evidence_text=f"{business.name} is recommended.",
        )
    else:
        comp = business.competitors.first()
        if comp:
            BrandMention.objects.create(
                ai_response=resp,
                monitoring_run=run,
                prompt=prompt,
                platform="gemini",
                entity_type=BrandMention.ENTITY_COMPETITOR,
                competitor=comp,
                brand_name=comp.name,
                sentiment=BrandMention.SENTIMENT_RECOMMENDED,
                is_recommended=True,
                evidence_text=f"{comp.name} is recommended.",
            )
    WeeklyMetric.objects.create(
        business=business,
        monitoring_run=run,
        week_start=run_dt.date(),
        week_end=run_dt.date(),
        platform="overall",
        total_planned=1,
        valid_responses=1,
        valid_searchable_responses=1,
        brand_mention_rate=100.0 if mentioned else 0.0,
        brand_mention_num=1 if mentioned else 0,
        brand_mention_den=1,
        website_citation_rate=0.0,
        website_citation_num=0,
        website_citation_den=1,
        recommendation_rate=100.0 if mentioned else 0.0,
        recommendation_num=1 if mentioned else 0,
        recommendation_den=1,
        share_of_voice_rate=100.0 if mentioned else 0.0,
        share_of_voice_num=1 if mentioned else 0,
        share_of_voice_den=1,
    )
    return run


def _seed_gsc_and_gbp(customer, business):
    gsc_conn = GoogleOAuthConnection.objects.create(
        customer=customer, service_type="gsc", status="connected"
    )
    gsc_map = SearchConsolePropertyMapping.objects.create(
        business=business,
        connection=gsc_conn,
        site_url="sc-domain:deccanheartcare.in",
        data_start_date=date.today() - timedelta(days=14),
        data_end_date=date.today() - timedelta(days=2),
        genai_available=True,
    )
    SearchConsoleDailyMetric.objects.create(
        business=business, mapping=gsc_map, metric_date=date.today() - timedelta(days=3),
        scope="overall", clicks=25, impressions=600, ctr=4.17, avg_position=6.5,
    )
    SearchConsoleDailyMetric.objects.create(
        business=business, mapping=gsc_map, metric_date=date.today() - timedelta(days=3),
        scope="generativeAi", clicks=4, impressions=120, ctr=3.33, avg_position=None,
    )
    SearchConsoleDimensionRow.objects.create(
        business=business, mapping=gsc_map, scope="overall", dimension_type="page",
        dimension_value="https://www.deccanheartcare.in/cardiology",
        start_date=date.today() - timedelta(days=14), end_date=date.today() - timedelta(days=2),
        clicks=2, impressions=250, ctr=0.8, avg_position=7.1,
    )
    SearchConsoleDimensionRow.objects.create(
        business=business, mapping=gsc_map, scope="overall", dimension_type="query",
        dimension_value="SECRET_CUSTOMER_GSC_QUERY_TOKEN",
        start_date=date.today() - timedelta(days=14), end_date=date.today() - timedelta(days=2),
        clicks=2, impressions=100, ctr=2.0, avg_position=5.0,
    )
    gbp_conn = GoogleOAuthConnection.objects.create(
        customer=customer, service_type="gbp", status="connected"
    )
    gbp_map = BusinessProfileLocationMapping.objects.create(
        business=business,
        connection=gbp_conn,
        account_name="accounts/1",
        location_name="locations/1",
        location_title="Deccan Heart Hospital",
        primary_category="Hospital",
        phone_number="",
        website_uri="https://www.deccanheartcare.in",
        completeness_score=65.0,
        completeness_details={"items": [], "missing_labels": ["Phone Number", "Business Hours"]},
    )
    BusinessProfileDailyMetric.objects.create(
        business=business, mapping=gbp_map, metric_date=date.today() - timedelta(days=3),
        metric_type="WEBSITE_CLICKS", value=18,
    )
    BusinessProfileDailyMetric.objects.create(
        business=business, mapping=gbp_map, metric_date=date.today() - timedelta(days=3),
        metric_type="BUSINESS_IMPRESSIONS_MOBILE_SEARCH", value=340,
    )


@pytest.mark.django_db
def test_unified_overview_dashboard_and_optional_integrations(client, customer_a, business_a):
    _seed_gemini_run(business_a, mentioned=False, days_ago=1)
    client.force_login(customer_a)

    # Works cleanly with zero Google integrations connected (2 data-source cards, no GBP card until ready/connected)
    r0 = client.get(reverse("dashboard:overview"))
    assert r0.status_code == 200
    html0 = r0.content.decode()
    assert "AI Answer Visibility" in html0
    assert "Google Search Performance" in html0
    assert "Local Business Performance" not in html0
    assert "Growth Progress &amp; Top 3 Recommended Actions" in html0

    # Works cleanly with both connected (expands to 3 data-source cards)
    _seed_gsc_and_gbp(customer_a, business_a)
    r1 = client.get(reverse("dashboard:overview"))
    assert r1.status_code == 200
    html1 = r1.content.decode()
    assert "Local Business Performance" in html1
    assert "600" in html1  # Organic impressions
    assert "120" in html1  # GenAI impressions
    assert "340" in html1  # GBP impressions

    # Business Creation form still has NO mandatory integration or question/answer limits
    bc = client.get(reverse("businesses:create"))
    assert bc.status_code == 200
    bc_html = bc.content.decode()
    assert "Connect Google Search Console" not in bc_html
    assert "question limit" not in bc_html.lower()


@pytest.mark.django_db
def test_growth_center_assistant_targets_roadmap_tasks_drafts_and_progress(client, customer_a, customer_b, business_a):
    _seed_gemini_run(business_a, mentioned=False, days_ago=5)
    _seed_gsc_and_gbp(customer_a, business_a)

    client.force_login(customer_a)

    # 1. Growth plan (legacy overview redirects cleanly)
    ov = client.get(reverse("growth:overview", args=[business_a.id]), follow=True)
    assert ov.status_code == 200

    # 2. AI Growth Assistant (grounded in stored data, keeps sources separate)
    a_resp = client.post(
        reverse("growth:assistant", args=[business_a.id]),
        {"business_id": business_a.id, "question": "Why is my website getting Google impressions but fewer clicks?"},
    )
    assert a_resp.status_code == 302
    msg = GrowthAssistantMessage.objects.filter(role="assistant").last()
    assert "cardiology" in msg.content.lower()
    assert "search_console_organic" in msg.context_sources_used

    a_resp2 = client.post(
        reverse("growth:assistant", args=[business_a.id]),
        {"business_id": business_a.id, "question": "How is my website performing in Google AI Overviews?"},
    )
    assert a_resp2.status_code == 302
    msg2 = GrowthAssistantMessage.objects.filter(role="assistant").last()
    assert "120" in msg2.content
    assert "separate" in msg2.content.lower()

    # 3. Data-driven Targets
    client.post(reverse("growth:targets_generate", args=[business_a.id]), {"business_id": business_a.id})
    targets = list(GrowthTarget.objects.filter(business=business_a))
    assert len(targets) >= 4
    sources = {t.data_source for t in targets}
    assert {"gemini_geo", "search_console_organic", "search_console_genai", "google_business_profile"}.issubset(sources)

    first_t = targets[0]
    client.post(
        reverse("growth:target_action", args=[business_a.id, first_t.id]),
        {"business_id": business_a.id, "action": "accept"},
    )
    first_t.refresh_from_db()
    assert first_t.status == GrowthTarget.STATUS_ACCEPTED

    # 4. 30-day & 90-day Roadmaps
    client.post(reverse("growth:roadmap_generate", args=[business_a.id]), {"business_id": business_a.id, "horizon_days": "90"})
    rm = GrowthRoadmap.objects.get(business=business_a, horizon_days=90)
    assert rm.tasks.count() >= 6
    cats = set(rm.tasks.values_list("category", flat=True))
    assert {"website", "google_search", "google_business_profile", "gemini_geo"}.issubset(cats)

    # 5. Task lifecycle + editable AI Content Draft (never auto-published)
    task = rm.tasks.first()
    client.post(
        reverse("growth:task_generate_draft", args=[business_a.id, task.id]),
        {"business_id": business_a.id, "draft_type": "consistency_check"},
    )
    draft = TaskContentDraft.objects.get(task=task)
    assert "Phone Number" in draft.content or "missing" in draft.content.lower()
    assert draft.is_approved_by_customer is False

    # Complete task (captures baseline)
    client.post(
        reverse("growth:task_update_status", args=[business_a.id, task.id]),
        {"business_id": business_a.id, "status": "completed", "change_summary": "Updated cardiology service page and FAQs."},
    )
    task.refresh_from_db()
    assert task.status == GrowthTask.STATUS_COMPLETED
    assert task.baseline_snapshot.get("gemini") is not None

    # Before subsequent run: progress shows awaiting data
    p_before = client.get(reverse("growth:progress", args=[business_a.id]))
    assert p_before.status_code == 200
    assert "Awaiting subsequent" in p_before.content.decode()
    assert "do not by themselves prove causation" in p_before.content.decode()

    # Add post-completion monitoring run => before/after updates cleanly
    _seed_gemini_run(business_a, mentioned=True, days_ago=0)
    p_after = client.get(reverse("growth:progress", args=[business_a.id]))
    assert p_after.status_code == 200
    assert "100.0%" in p_after.content.decode()

    # Tenant B is completely isolated from Tenant A's Growth Center
    client.force_login(customer_b)
    assert client.get(reverse("growth:overview", args=[business_a.id])).status_code == 404
    assert client.get(reverse("growth:task_detail", args=[business_a.id, task.id])).status_code == 404


@pytest.mark.django_db
def test_admin_google_integrations_privacy_audit_and_role_guard(client, customer_a, business_a):
    _seed_gsc_and_gbp(customer_a, business_a)
    admin_user = User.objects.create_superuser(
        username="ops_admin", email="opsadmin@example.com", password="StrongAdminPassword123!"
    )

    # Customer blocked with 403
    client.force_login(customer_a)
    assert client.get(reverse("admin_portal:google_integrations")).status_code == 403

    # Admin can manage settings, secret is masked/never echoed, customer queries are NEVER visible
    client.force_login(admin_user)
    resp = client.post(
        reverse("admin_portal:google_integrations"),
        {
            "gsc_enabled": "on",
            "gbp_enabled": "on",
            "oauth_client_id": "new-client-id.apps.googleusercontent.com",
            "oauth_client_secret": "GOCSPX-super-secret-admin-key-9876",
            "gbp_cloud_project_id": "geo-prod-project",
            "gbp_approval_status": "pending_review",
            "gsc_default_lookback_days": "30",
            "gbp_default_lookback_days": "30",
            "sync_cooldown_minutes": "45",
        },
    )
    assert resp.status_code == 302
    cfg = GoogleIntegrationConfig.objects.get(pk=1)
    assert cfg.oauth_client_id == "new-client-id.apps.googleusercontent.com"
    assert cfg.encrypted_oauth_client_secret.startswith("enc::")
    assert cfg.gbp_approval_status == "pending_review"
    assert cfg.is_gbp_ready() is False
    assert AdminAuditLog.objects.filter(action="google_integrations.updated").exists()

    get_resp = client.get(reverse("admin_portal:google_integrations"))
    assert get_resp.status_code == 200
    html = get_resp.content.decode()
    assert "GOCSPX-super-secret-admin-key-9876" not in html
    assert "SECRET_CUSTOMER_GSC_QUERY_TOKEN" not in html


@pytest.mark.django_db
def test_multi_business_isolation_no_cross_business_mixing(client, customer_a, business_a):
    from apps.businesses.models import Business
    from apps.growth.services.context_builder import build_business_growth_context

    biz_2 = Business.objects.create(
        owner=customer_a,
        name="Secunderabad Dental Studio",
        website_url="https://www.secdental.example",
        category="Dental Clinic",
        country="India",
        city="Secunderabad",
        contact_email="hi@secdental.example",
    )
    _seed_gemini_run(business_a, mentioned=False, days_ago=2)
    _seed_gsc_and_gbp(customer_a, business_a)

    # biz_2 must NOT inherit any Gemini, GSC, or GBP data from business_a
    ctx_2 = build_business_growth_context(biz_2)
    assert ctx_2["gemini"]["has_data"] is False
    assert ctx_2["gsc_organic"]["has_data"] is False
    assert ctx_2["gsc_genai"]["has_data"] is False
    assert ctx_2["gbp"]["connected"] is False

    client.force_login(customer_a)
    client.post(
        reverse("growth:assistant", args=[biz_2.id]),
        {"business_id": biz_2.id, "question": "Why is my website getting Google impressions but fewer clicks?"},
    )
    msg_2 = GrowthAssistantMessage.objects.filter(thread__business=biz_2, role="assistant").last()
    assert "deccanheartcare" not in msg_2.content.lower()
    assert "cardiology" not in msg_2.content.lower()
    assert "not synced" in msg_2.content.lower() or "no google search console" in msg_2.content.lower()

    # Growth plan explicitly distinguishes measured baseline vs AI-proposed goal (not guaranteed)
    client.post(reverse("growth:targets_generate", args=[business_a.id]), {"business_id": business_a.id})
    t_page = client.get(reverse("growth:targets", args=[business_a.id]), follow=True)
    assert t_page.status_code == 200
    t_html = t_page.content.decode()
    assert "AI-proposed" in t_html
    assert "Baseline (measured)" in t_html
    assert "not guaranteed" in t_html.lower()


@pytest.mark.django_db
def test_encryption_key_check_fixed_redirect_and_credit_reconciliation(
    client, customer_a, business_a, settings, monkeypatch
):
    from datetime import date
    from decimal import Decimal
    from django.core.exceptions import ImproperlyConfigured
    from django.test import RequestFactory
    from apps.google_integrations.apps import check_google_token_encryption_key
    from apps.google_integrations.services.oauth_service import get_callback_uri
    from apps.google_integrations.token_crypto import decrypt_secret, encrypt_secret
    from apps.growth.models import GrowthAssistantThread
    from apps.growth.services.assistant_service import ask_growth_assistant
    from apps.subscriptions.credit_services import (
        InsufficientCreditsError,
        consume_single_operation_credit,
        reconcile_credit_ledger,
    )
    from apps.subscriptions.models import CreditBalance, ProviderCreditRate

    # 1. Fixed redirect URI override works for reverse proxies
    settings.GOOGLE_OAUTH_REDIRECT_BASE_URL = "https://geo.example.com"
    rf = RequestFactory()
    req = rf.get("/")
    assert get_callback_uri(req, "gsc") == "https://geo.example.com/integrations/google/oauth/gsc/callback/"

    # 2. Missing GOOGLE_TOKEN_ENCRYPTION_KEY raises error in production check & encrypt_secret
    monkeypatch.delenv("GOOGLE_TOKEN_ENCRYPTION_KEY", raising=False)
    settings.GOOGLE_TOKEN_ENCRYPTION_KEY = ""
    settings.ENVIRONMENT = "production"
    errs = check_google_token_encryption_key(None)
    assert any(e.id == "google_integrations.E001" for e in errs)
    with pytest.raises(ImproperlyConfigured):
        encrypt_secret("ya29.test")

    # 3. With dedicated Fernet key set, security check returns [] and round-trips cleanly
    from cryptography.fernet import Fernet
    key = Fernet.generate_key().decode()
    settings.GOOGLE_TOKEN_ENCRYPTION_KEY = key
    assert check_google_token_encryption_key(None) == []
    ct = encrypt_secret("1//refresh-test-value")
    assert ct.startswith("enc::")
    assert decrypt_secret(ct) == "1//refresh-test-value"

    # 4. Duplicate-question repeat guard reuses recent assistant message without duplicating rows
    thread = GrowthAssistantThread.objects.create(business=business_a, customer=customer_a, title="Repeat check")
    m1 = ask_growth_assistant(thread=thread, business=business_a, customer=customer_a, question="How is my visibility?")
    m2 = ask_growth_assistant(thread=thread, business=business_a, customer=customer_a, question="how is my visibility?")
    assert m1.id == m2.id
    assert thread.messages.count() == 2

    # 5. consume_single_operation_credit preserves CreditBalance invariants & enforces balance
    ProviderCreditRate.objects.create(
        provider="gemini",
        model="gemini-2.5-flash",
        operation_type=ProviderCreditRate.OP_GROWTH_ASSISTANT,
        search_mode=ProviderCreditRate.SEARCH_NON_SEARCH,
        version_label="v1-growth-comm",
        credits_per_unit=Decimal("3.00"),
        effective_from=date(2026, 1, 1),
        is_active=True,
        is_placeholder=False,
    )
    charged = consume_single_operation_credit(
        business=business_a,
        provider="gemini",
        model="gemini-2.5-flash",
        operation_type=ProviderCreditRate.OP_GROWTH_ASSISTANT,
        actor=customer_a,
        effective_mode="live",
    )
    assert charged == Decimal("3.00")
    assert reconcile_credit_ledger()["ok"] is True

    # Force zero balance => InsufficientCreditsError raised cleanly (never swallowed)
    CreditBalance.objects.filter(customer=customer_a).update(available_credits=Decimal("0.00"))
    with pytest.raises(InsufficientCreditsError):
        consume_single_operation_credit(
            business=business_a,
            provider="gemini",
            model="gemini-2.5-flash",
            operation_type=ProviderCreditRate.OP_GROWTH_ASSISTANT,
            actor=customer_a,
            effective_mode="live",
        )

