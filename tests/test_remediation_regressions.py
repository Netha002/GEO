"""Regression tests covering remediation findings across Priorities 3, 4, 6, and 7."""
from datetime import timedelta
from importlib import import_module
from unittest.mock import patch

import pytest
from django.core import mail
from django.core.files.base import ContentFile
from django.urls import reverse
from django.utils import timezone

from apps.accounts.plans import (
    PlanLimitError,
    check_allowed_platforms,
    check_can_add_questions,
    check_can_create_business,
    check_monitoring_frequency,
    check_monthly_execution_quota,
)
from apps.businesses.models import Business
from apps.dashboard.templatetags.geo_extras import sanitize_html_fragment, safe_http_url
from apps.monitoring.models import (
    AIProviderSetting,
    AIResponse,
    APIUsageLog,
    Citation,
    MonitoringRun,
    MonitoringSchedule,
    ProviderExecution,
    WeeklyMetric,
)
from apps.monitoring.services.monitoring_orchestrator import (
    ProviderExecutionInProgressError,
    _claim_provider_execution,
    build_execution_records,
    compute_historical_deltas,
    create_monitoring_run,
    execute_single_provider_execution,
    finalize_monitoring_run,
)
from apps.monitoring.tasks import (
    execute_monitoring_run_task,
    execute_single_execution_task,
    run_scheduled_weekly_monitoring,
)
from apps.prompts.models import GeoPrompt
from apps.reports.models import MonthlyReport
from apps.reports.services.email_delivery import send_monthly_report_email
from apps.reports.tasks import generate_monthly_report_task
from integrations.base_provider import CitationItem, ProviderRateLimitError, ProviderResult, UsageInfo


@pytest.fixture(autouse=True)
def _enable_openai_for_remediation_tests(request):
    """Legacy regression tests exercise both OpenAI and Gemini."""
    marker = request.node.get_closest_marker("django_db")
    if not marker:
        return
    if marker.kwargs.get("transaction"):
        request.getfixturevalue("transactional_db")
    else:
        request.getfixturevalue("db")
    AIProviderSetting.objects.update_or_create(provider="openai", defaults={"is_enabled": True})
    AIProviderSetting.objects.update_or_create(provider="gemini", defaults={"is_enabled": True})


def test_provider_html_sanitizer_strips_xss_and_keeps_safe_links():
    dirty = (
        "<div class='gemini-search-suggestions'>"
        "<script>alert('xss')</script>"
        "<a href='https://www.google.com/search?q=test' onclick='alert(1)'>Safe Link</a>"
        "<a href='javascript:alert(2)'>Bad JS Link</a>"
        "<img src=x onerror='alert(3)'>"
        "</div>"
    )
    cleaned = sanitize_html_fragment(dirty)
    assert "<script" not in cleaned.lower()
    assert "onclick" not in cleaned.lower()
    assert "javascript:" not in cleaned.lower()
    assert "onerror" not in cleaned.lower()
    assert "https://www.google.com/search?q=test" in cleaned
    assert 'rel="noopener noreferrer"' in cleaned
    assert safe_http_url("javascript:alert(1)") == ""
    assert safe_http_url("https://example.com/a") == "https://example.com/a"


@pytest.mark.django_db
def test_execution_idempotency_and_exact_once_usage_accounting(business_a, monkeypatch):
    from apps.subscriptions.models import ProviderCreditRate
    from decimal import Decimal

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-idempotency-key")
    ProviderCreditRate.objects.create(
        provider="openai",
        model="gpt-4o-mini",
        operation_type=ProviderCreditRate.OP_ANSWER,
        search_mode=ProviderCreditRate.SEARCH_ENABLED,
        version_label="v2-idem-comm",
        credits_per_unit=Decimal("2.00"),
        effective_from=timezone.localdate(),
        is_active=True,
        is_placeholder=False,
    )
    run = create_monitoring_run(business=business_a, platforms=["openai"])
    ex = run.executions.first()

    call_count = {"n": 0}

    class SingleSuccessProvider:
        platform_name = "openai"
        model = "gpt-4o-mini"

        def execute_question(self, question, **kwargs):
            call_count["n"] += 1
            return ProviderResult(
                platform="openai",
                model="gpt-4o-mini",
                question=question,
                answer="Deccan Heart Care is recommended for cardiology.",
                search_executed=True,
                citations=[CitationItem(url="https://www.deccanheartcare.in/cardiology", source_type="url_citation", is_explicit_citation=True)],
                retrieved_sources=[
                    CitationItem(url="https://www.deccanheartcare.in/cardiology", source_type="search_source", is_explicit_citation=False),
                    CitationItem(url="https://www.uncited-source.com/info", source_type="search_source", is_explicit_citation=False),
                ],
                usage=UsageInfo(input_tokens=10, output_tokens=20, total_tokens=30, search_calls=1),
                is_mock=False,
            )

    monkeypatch.setattr(
        "apps.monitoring.services.monitoring_orchestrator.ProviderFactory.get_provider",
        classmethod(lambda cls, p, **kw: SingleSuccessProvider()),
    )

    execute_single_provider_execution(ex, provider_mode="live")
    # Second delivery of the same succeeded execution must be a complete no-op
    execute_single_provider_execution(ex, provider_mode="live")

    assert call_count["n"] == 1
    assert AIResponse.objects.filter(execution=ex).count() == 1
    assert APIUsageLog.objects.filter(execution=ex).count() == 1
    # Explicit citation and retrieved-only source stored separately
    assert Citation.objects.filter(ai_response__execution=ex, is_explicit_citation=True).count() == 1
    assert Citation.objects.filter(ai_response__execution=ex, is_explicit_citation=False).count() == 1


@pytest.mark.django_db
def test_active_worker_lock_prevents_concurrent_duplicate_execution(business_a, monkeypatch):
    run = create_monitoring_run(business=business_a, platforms=["openai"])
    ex = run.executions.first()
    ex.status = ProviderExecution.STATUS_RUNNING
    ex.locked_at = timezone.now()
    ex.save(update_fields=["status", "locked_at"])

    called = {"n": 0}

    class ShouldNotRun:
        platform_name = "openai"
        model = "gpt-4o-mini"

        def execute_question(self, *args, **kwargs):
            called["n"] += 1
            raise AssertionError("Locked execution should not be re-invoked!")

    monkeypatch.setattr(
        "apps.monitoring.services.monitoring_orchestrator.ProviderFactory.get_provider",
        classmethod(lambda cls, p, **kw: ShouldNotRun()),
    )
    execute_single_provider_execution(ex)
    assert called["n"] == 0


@pytest.mark.django_db
def test_single_layer_retry_policy_respects_max_retries(business_a, settings, monkeypatch):
    settings.MAX_MONITORING_RETRIES = 2
    run = create_monitoring_run(business=business_a, platforms=["openai"])
    # Keep only 1 execution to count attempts precisely
    first_exec = run.executions.first()
    run.executions.exclude(pk=first_exec.pk).delete()

    attempts = {"n": 0}

    class AlwaysRateLimited:
        platform_name = "openai"
        model = "gpt-4o-mini"

        def execute_question(self, *args, **kwargs):
            attempts["n"] += 1
            raise ProviderRateLimitError("429 simulated")

    monkeypatch.setattr(
        "apps.monitoring.services.monitoring_orchestrator.ProviderFactory.get_provider",
        classmethod(lambda cls, p, **kw: AlwaysRateLimited()),
    )
    monkeypatch.setattr("apps.monitoring.tasks.time.sleep", lambda s: None)

    execute_monitoring_run_task.run(run.id)
    # 1 initial + 2 retries = 3 total attempts (no nested multiplication!)
    assert attempts["n"] == 3
    assert APIUsageLog.objects.filter(execution=first_exec).count() == 3


@pytest.mark.django_db
def test_historical_deltas_compare_previous_distinct_week_and_month(business_a):
    base_week = timezone.localdate() - timedelta(days=timezone.localdate().weekday())
    # 5 weeks ago (MoM anchor)
    w_m5 = base_week - timedelta(weeks=5)
    # 1 week ago (WoW anchor)
    w_m1 = base_week - timedelta(weeks=1)

    WeeklyMetric.objects.create(
        business=business_a, week_start=w_m5, week_end=w_m5 + timedelta(days=6),
        platform="overall", brand_mention_rate=20.0, website_citation_rate=10.0,
    )
    WeeklyMetric.objects.create(
        business=business_a, week_start=w_m1, week_end=w_m1 + timedelta(days=6),
        platform="overall", brand_mention_rate=40.0, website_citation_rate=25.0,
    )
    # Two runs in the CURRENT week — WoW MUST compare against w_m1, NOT the earlier same-week run!
    WeeklyMetric.objects.create(
        business=business_a, week_start=base_week, week_end=base_week + timedelta(days=6),
        platform="overall", brand_mention_rate=55.0, website_citation_rate=30.0,
        calculated_at=timezone.now() - timedelta(hours=2),
    )
    latest = WeeklyMetric.objects.create(
        business=business_a, week_start=base_week, week_end=base_week + timedelta(days=6),
        platform="overall", brand_mention_rate=70.0, website_citation_rate=50.0,
        calculated_at=timezone.now(),
    )

    deltas = compute_historical_deltas(business_a, platform="overall")
    assert deltas["latest"].id == latest.id
    assert deltas["previous_week"].week_start == w_m1
    assert deltas["wow_deltas"]["brand_mention_rate"] == 30.0  # 70 - 40, NOT 70 - 55!
    assert deltas["previous_month"].week_start == w_m5
    assert deltas["mom_deltas"]["brand_mention_rate"] == 50.0  # 70 - 20


@pytest.mark.django_db
def test_overview_and_citation_charts_use_latest_records_chronologically(client, customer_a, business_a):
    base_week = timezone.localdate() - timedelta(days=timezone.localdate().weekday())
    # Create 20 weekly metrics; overview chart must show latest 16 in ascending chronological order
    for i in range(20):
        ws = base_week - timedelta(weeks=19 - i)
        WeeklyMetric.objects.create(
            business=business_a, week_start=ws, week_end=ws + timedelta(days=6),
            platform="overall", brand_mention_rate=float(i * 5),
        )
    # Create 15 runs; citation chart must show latest 12 in ascending chronological order
    for i in range(15):
        started = timezone.now() - timedelta(days=14 - i)
        MonitoringRun.objects.create(business=business_a, started_at=started, status=MonitoringRun.STATUS_COMPLETED)

    client.force_login(customer_a)
    resp = client.get(reverse("dashboard:overview"))
    assert resp.status_code == 200
    labels = resp.context["chart_payload"]["labels"]
    assert len(labels) == 16
    assert labels[-1] == base_week.strftime("%d %b %Y")
    assert labels[0] == (base_week - timedelta(weeks=15)).strftime("%d %b %Y")

    cit_resp = client.get(reverse("dashboard:citations", args=[business_a.id]), follow=True)
    assert cit_resp.status_code == 200
    assert "Cited Sources" in cit_resp.content.decode()


@pytest.mark.django_db
def test_overview_uses_json_script_escaping_against_xss(client, customer_a, business_a):
    business_a.name = "Safe</script><script>alert(1)</script>Hospital"
    business_a.save()
    create_monitoring_run(business=business_a, platforms=["openai"])
    client.force_login(customer_a)
    resp = client.get(reverse("dashboard:overview"))
    body = resp.content.decode("utf-8")
    assert '<script id="dashboardChartPayload" type="application/json">' in body
    assert "</script><script>alert(1)</script>" not in body


@pytest.mark.django_db
def test_weekly_schedule_dispatcher_advances_empty_duplicate_and_handles_dispatch_failure(customer_a, business_a):
    past = timezone.now() - timedelta(hours=2)
    schedule = MonitoringSchedule.objects.create(business=business_a, is_enabled=True, next_run_at=past)

    # 1. Dispatch failure marks run failed and clears period_key so week isn't permanently blocked
    with patch("apps.monitoring.tasks.execute_monitoring_run_task.delay", side_effect=RuntimeError("Redis down")):
        res = run_scheduled_weekly_monitoring()
    assert business_a.id in res["dispatch_failed_businesses"]
    failed_run = MonitoringRun.objects.filter(business=business_a).first()
    assert failed_run.status == MonitoringRun.STATUS_FAILED
    assert failed_run.period_key == ""

    # 2. Duplicate scheduled run advances schedule instead of staying overdue
    create_monitoring_run(business=business_a, trigger_type=MonitoringRun.TRIGGER_SCHEDULED, platforms=["openai"])
    schedule.next_run_at = past
    schedule.save(update_fields=["next_run_at"])
    res_dup = run_scheduled_weekly_monitoring()
    assert business_a.id in res_dup["skipped_businesses"]
    schedule.refresh_from_db()
    assert schedule.next_run_at > timezone.now()

    # 3. Business with NO approved/active questions advances schedule instead of retrying hourly forever
    from apps.businesses.models import Business
    empty_biz = Business.objects.create(
        owner=customer_a, name="Empty Biz", website_url="https://empty.example.com",
        category="Clinic", city="Delhi", contact_email="e@example.com",
    )
    empty_sched = MonitoringSchedule.objects.create(business=empty_biz, is_enabled=True, next_run_at=past)
    res_empty = run_scheduled_weekly_monitoring()
    assert empty_biz.id in res_empty["skipped_businesses"]
    empty_sched.refresh_from_db()
    assert empty_sched.next_run_at > timezone.now()


@pytest.mark.django_db
def test_generate_monthly_report_task_persists_user_id(customer_a, business_a, tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    with patch("apps.reports.tasks.generate_monthly_pdf_report") as mock_gen:
        mock_gen.return_value = MonthlyReport(
            id=1, business=business_a, report_year=2026, report_month=12,
            status=MonthlyReport.STATUS_GENERATED, generated_by=customer_a,
        )
        out = generate_monthly_report_task(business_a.id, 2026, 12, user_id=customer_a.id, send_email=False)
        mock_gen.assert_called_once_with(business_a, 2026, 12, generated_by=customer_a)
        assert out["generated_by_id"] == customer_a.id


# --- Monitoring run lifecycle & concurrency regression tests ---


@pytest.mark.django_db
def test_two_workers_claiming_same_execution_only_one_succeeds(business_a):
    run = create_monitoring_run(business=business_a, platforms=["openai"])
    ex = run.executions.first()

    _, attempt1, state1 = _claim_provider_execution(ex.id)
    _, attempt2, state2 = _claim_provider_execution(ex.id)

    assert state1 == "claimed"
    assert attempt1 == 1
    assert state2 == "in_progress"
    assert attempt2 is None
    ex.refresh_from_db()
    assert ex.attempt_count == 1
    assert ex.status == ProviderExecution.STATUS_RUNNING


@pytest.mark.django_db
def test_worker_encountering_running_execution_raises_and_does_not_complete_run(business_a):
    run = create_monitoring_run(business=business_a, platforms=["openai"])
    execs = list(run.executions.order_by("id"))
    execs[0].status = ProviderExecution.STATUS_SUCCESS
    execs[0].save(update_fields=["status"])
    execs[1].status = ProviderExecution.STATUS_RUNNING
    execs[1].locked_at = timezone.now()
    execs[1].save(update_fields=["status", "locked_at"])

    with pytest.raises(ProviderExecutionInProgressError):
        execute_single_provider_execution(execs[1], raise_on_locked=True)

    res = execute_monitoring_run_task.run(run.id)
    assert res["status"] == MonitoringRun.STATUS_RUNNING
    assert res["non_terminal"] == 1
    assert res["locked_skipped"] == 1
    run.refresh_from_db()
    assert run.status == MonitoringRun.STATUS_RUNNING
    assert run.completed_at is None


@pytest.mark.django_db
def test_finalize_monitoring_run_status_transitions(business_a):
    # Pending executions -> MUST NOT finalize
    r_pending = create_monitoring_run(business=business_a, platforms=["openai"])
    out_pending = finalize_monitoring_run(r_pending)
    assert out_pending.status == MonitoringRun.STATUS_PENDING
    assert out_pending.completed_at is None
    assert not WeeklyMetric.objects.filter(monitoring_run=r_pending).exists()

    # Running execution -> MUST NOT finalize
    r_running = create_monitoring_run(business=business_a, platforms=["openai"])
    r_running.executions.update(status=ProviderExecution.STATUS_RUNNING, locked_at=timezone.now())
    out_running = finalize_monitoring_run(r_running)
    assert out_running.status == MonitoringRun.STATUS_RUNNING
    assert out_running.completed_at is None

    # All successful -> COMPLETED & idempotent on repeated finalization
    r_ok = create_monitoring_run(business=business_a, platforms=["openai"])
    r_ok.executions.update(status=ProviderExecution.STATUS_SUCCESS)
    fin1 = finalize_monitoring_run(r_ok)
    assert fin1.status == MonitoringRun.STATUS_COMPLETED
    assert fin1.completed_at is not None
    first_completed_at = fin1.completed_at
    fin2 = finalize_monitoring_run(r_ok)
    assert fin2.status == MonitoringRun.STATUS_COMPLETED
    assert fin2.completed_at == first_completed_at

    # Mixture of success + failed -> PARTIAL
    r_partial = create_monitoring_run(business=business_a, platforms=["openai"])
    e_list = list(r_partial.executions.order_by("id"))
    e_list[0].status = ProviderExecution.STATUS_SUCCESS
    e_list[0].save(update_fields=["status"])
    e_list[1].status = ProviderExecution.STATUS_FAILED
    e_list[1].save(update_fields=["status"])
    fin_partial = finalize_monitoring_run(r_partial)
    assert fin_partial.status == MonitoringRun.STATUS_PARTIAL
    assert fin_partial.completed_executions == 1
    assert fin_partial.failed_executions == 1


@pytest.mark.django_db
def test_celery_single_task_redelivery_makes_no_duplicate_api_calls(business_a, monkeypatch):
    run = create_monitoring_run(business=business_a, platforms=["openai"])
    ex = run.executions.first()
    calls = {"n": 0}

    class FakeProvider:
        platform_name = "openai"
        model = "gpt-4o-mini"

        def execute_question(self, question, **kwargs):
            calls["n"] += 1
            return ProviderResult(
                platform="openai",
                model="gpt-4o-mini",
                question=question,
                answer="Deccan Heart Care is recommended.",
                search_executed=True,
                citations=[],
                usage=UsageInfo(total_tokens=15, search_calls=1),
            )

    monkeypatch.setattr(
        "apps.monitoring.services.monitoring_orchestrator.ProviderFactory.get_provider",
        classmethod(lambda cls, p, **kw: FakeProvider()),
    )
    first = execute_single_execution_task.run(ex.id)
    redelivered = execute_single_execution_task.run(ex.id)
    assert first["status"] == ProviderExecution.STATUS_SUCCESS
    assert redelivered["status"] == ProviderExecution.STATUS_SUCCESS
    assert calls["n"] == 1
    assert APIUsageLog.objects.filter(execution=ex).count() == 1


# --- Legacy citation migration classification test ---


@pytest.mark.django_db
def test_legacy_citation_migration_preserves_unknown_records_safely(business_a):
    mig = import_module("apps.monitoring.migrations.0002_remediation_fields")
    run = create_monitoring_run(business=business_a, platforms=["openai"])
    ex = run.executions.first()
    ex.status = ProviderExecution.STATUS_SUCCESS
    ex.search_executed = True
    ex.save(update_fields=["status", "search_executed"])
    ai_resp = AIResponse.objects.create(execution=ex, answer_text="Sample answer")

    c_oa_cited = Citation.objects.create(
        ai_response=ai_resp, monitoring_run=run, platform="openai",
        original_url="https://www.deccanheartcare.in/a", normalized_url="https://deccanheartcare.in/a",
        normalized_domain="deccanheartcare.in", classification=Citation.CLASS_CUSTOMER,
        source_type="url_citation", snippet="Deccan Heart Care", is_explicit_citation=None,
    )
    c_oa_source = Citation.objects.create(
        ai_response=ai_resp, monitoring_run=run, platform="openai",
        original_url="https://www.deccanheartcare.in/b", normalized_url="https://deccanheartcare.in/b",
        normalized_domain="deccanheartcare.in", classification=Citation.CLASS_CUSTOMER,
        source_type="search_source", snippet="", is_explicit_citation=None,
    )
    c_gm_supported = Citation.objects.create(
        ai_response=ai_resp, monitoring_run=run, platform="gemini",
        original_url="https://www.example.com/sup", normalized_url="https://example.com/sup",
        normalized_domain="example.com", classification=Citation.CLASS_EXTERNAL,
        source_type="grounding_chunk", snippet="supporting segment", is_explicit_citation=None,
    )
    c_gm_unknown = Citation.objects.create(
        ai_response=ai_resp, monitoring_run=run, platform="gemini",
        original_url="https://www.deccanheartcare.in/unk", normalized_url="https://deccanheartcare.in/unk",
        normalized_domain="deccanheartcare.in", classification=Citation.CLASS_CUSTOMER,
        source_type="grounding_chunk", snippet="", is_explicit_citation=None,
    )
    c_legacy_ann = Citation.objects.create(
        ai_response=ai_resp, monitoring_run=run, platform="openai",
        original_url="https://www.legacy.com/", normalized_url="https://legacy.com/",
        normalized_domain="legacy.com", classification=Citation.CLASS_EXTERNAL,
        source_type="annotation", snippet="", is_explicit_citation=None,
    )

    from django.apps import apps as django_apps
    mig.classify_legacy_citations(django_apps, None)

    for obj in (c_oa_cited, c_oa_source, c_gm_supported, c_gm_unknown, c_legacy_ann):
        obj.refresh_from_db()

    assert c_oa_cited.is_explicit_citation is True
    assert c_oa_cited.has_supporting_segment is True
    assert c_oa_source.is_explicit_citation is False
    assert c_gm_supported.is_explicit_citation is True
    assert c_gm_supported.has_supporting_segment is True
    assert c_gm_unknown.is_explicit_citation is None
    assert c_legacy_ann.is_explicit_citation is None
    assert Citation.objects.filter(ai_response=ai_resp).count() == 5

    # Only verified explicit citations enter build_execution_records cited_urls
    recs = build_execution_records(run)
    cited_urls = {u["url"] for u in recs[0].cited_urls}
    assert "https://www.deccanheartcare.in/a" in cited_urls
    assert "https://www.example.com/sup" in cited_urls
    assert "https://www.deccanheartcare.in/b" not in cited_urls
    assert "https://www.deccanheartcare.in/unk" not in cited_urls
    assert "https://www.legacy.com/" not in cited_urls


# --- Monthly report email delivery tests ---


@pytest.mark.django_db
def test_monthly_report_email_delivery_idempotency_and_failure_safety(customer_a, business_a, tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.DEFAULT_FROM_EMAIL = "reports@test.local"
    settings.SITE_BASE_URL = "https://portal.test.local"

    report = MonthlyReport.objects.create(
        business=business_a,
        report_year=2026,
        report_month=11,
        period_start=timezone.localdate().replace(day=1),
        period_end=timezone.localdate(),
        status=MonthlyReport.STATUS_GENERATED,
        summary_data={"executive_summary": "Sample executive summary."},
        generated_by=customer_a,
    )
    report.pdf_file.save("test-report.pdf", ContentFile(b"%PDF-1.4 sample pdf"), save=True)

    # First send succeeds with PDF attached and no duplicate on retry
    sent = send_monthly_report_email(report)
    assert sent.email_status == MonthlyReport.EMAIL_SENT
    assert sent.email_recipient == business_a.contact_email
    assert sent.email_sent_at is not None
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [business_a.contact_email]
    assert len(mail.outbox[0].attachments) == 1
    assert "portal.test.local" in mail.outbox[0].body

    # Retry does NOT send duplicate email
    send_monthly_report_email(report)
    assert len(mail.outbox) == 1

    # Email backend failure preserves generated PDF report intact
    report.email_status = MonthlyReport.EMAIL_NOT_SENT
    report.save(update_fields=["email_status"])
    with patch("django.core.mail.EmailMessage.send", side_effect=RuntimeError("SMTP unavailable")):
        failed = send_monthly_report_email(report)
    assert failed.email_status == MonthlyReport.EMAIL_FAILED
    assert failed.status == MonthlyReport.STATUS_GENERATED
    assert bool(failed.pdf_file) is True
    assert "SMTP unavailable" in failed.email_error

    # Customer opt-out skips sending
    customer_a.profile.receive_monthly_reports = False
    customer_a.profile.save(update_fields=["receive_monthly_reports"])
    report.email_status = MonthlyReport.EMAIL_NOT_SENT
    report.save(update_fields=["email_status"])
    skipped = send_monthly_report_email(report)
    assert skipped.email_status == MonthlyReport.EMAIL_SKIPPED


# --- Subscription & usage enforcement tests ---


@pytest.mark.django_db
def test_subscription_and_usage_limits_enforced_server_side(customer_a, business_a, settings):
    # Enforce explicit plan override limits (max_businesses=1, max_questions=2, openai only, 7d, 3 execs)
    customer_a.profile.plan_tier = "starter"
    customer_a.profile.max_businesses = 1
    customer_a.profile.save(update_fields=["plan_tier", "max_businesses"])
    settings.PLAN_LIMITS_OVERRIDES = {
        "starter": {
            "max_businesses": 1,
            "max_questions_per_business": 2,
            "allowed_platforms": ("openai",),
            "min_frequency_days": 7,
            "max_monthly_executions": 3,
        }
    }
    # Max businesses
    with pytest.raises(PlanLimitError, match="business"):
        check_can_create_business(customer_a)

    # Max questions per business (business_a already has 2 prompts)
    with pytest.raises(PlanLimitError, match="question"):
        check_can_add_questions(business_a, add_count=1)

    # Allowed AI platforms
    with pytest.raises(PlanLimitError, match="GEMINI"):
        check_allowed_platforms(customer_a, ["openai", "gemini"])
    assert check_allowed_platforms(customer_a, ["openai"]) == ["openai"]

    # Monitoring frequency restriction
    with pytest.raises(PlanLimitError, match="interval"):
        check_monitoring_frequency(customer_a, 1)

    # Monthly execution quota (2 prompts x 1 platform = 2 ok; second run needs 2 -> total 4 > 3)
    create_monitoring_run(business=business_a, platforms=["openai"])
    with pytest.raises(PlanLimitError, match="Monthly execution limit"):
        create_monitoring_run(business=business_a, platforms=["openai"])
    with pytest.raises(PlanLimitError, match="Monthly execution limit"):
        check_monthly_execution_quota(customer_a, 2)
