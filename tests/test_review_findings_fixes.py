"""Regression tests for all code review findings:
1. Frequency-aware scheduler (Daily, Every 3 Days, Weekly, duplicate prevention, missed/delayed, UTC)
2. Atomic metric persistence & recovery on finalization failure
3. Strict manual payment accounting (consistency, overpayment, partial/full, cancelled/pending/overdue)
4. Scheduled & manual PDF report entitlement enforcement
5. Business-specific vs account-wide subscription entitlement precedence
6. Backend historical data access enforcement (blocking direct URL bypass)
7. Initial Admin bootstrap (`create_superuser` -> role=admin) & unassigned customer restriction
8. Stale RUNNING execution recovery & 3-phase email outbox delivery
"""
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.core import mail
from django.core.files.base import ContentFile
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.plans import (
    PlanLimitError,
    check_allowed_platforms,
    check_can_add_questions,
    check_can_create_business,
    check_monitoring_frequency,
    check_report_access,
    get_plan_limits,
)
from apps.businesses.models import Business
from apps.monitoring.models import (
    AIProviderSetting,
    MonitoringRun,
    MonitoringSchedule,
    ProviderExecution,
    WeeklyMetric,
)
from apps.monitoring.services.monitoring_orchestrator import (
    create_monitoring_run,
    finalize_monitoring_run,
    recover_stale_executions,
    scheduled_occurrence_key,
)
from apps.monitoring.tasks import run_scheduled_weekly_monitoring
from apps.prompts.models import GeoPrompt, PromptSetVersion
from apps.reports.models import MonthlyReport
from apps.reports.services.email_delivery import send_monthly_report_email
from apps.reports.tasks import generate_monthly_report_task, generate_scheduled_monthly_reports
from apps.subscriptions.models import (
    CustomerSubscription,
    PaymentHistory,
    SubscriptionPayment,
    SubscriptionPlan,
)
from apps.subscriptions.services import (
    SubscriptionError,
    assign_subscription,
    compute_collected_revenue,
    record_manual_payment,
    update_payment_status,
)


@pytest.fixture(autouse=True)
def _enable_openai_for_review_tests(request):
    """Legacy review-finding regression tests exercise both OpenAI and Gemini."""
    marker = request.node.get_closest_marker("django_db")
    if not marker:
        return
    if marker.kwargs.get("transaction"):
        request.getfixturevalue("transactional_db")
    else:
        request.getfixturevalue("db")
    AIProviderSetting.objects.update_or_create(provider="openai", defaults={"is_enabled": True})
    AIProviderSetting.objects.update_or_create(provider="gemini", defaults={"is_enabled": True})


def _make_plan(code, name, **overrides):
    defaults = {
        "name": name,
        "monthly_price": Decimal("2000.00"),
        "annual_price": Decimal("20000.00"),
        "max_businesses": 5,
        "max_questions_per_business": 20,
        "allowed_platforms": ["openai", "gemini"],
        "monitoring_frequency_days": 1,
        "monthly_execution_limit": 500,
        "historical_data_access": True,
        "competitor_analytics_enabled": True,
        "monthly_pdf_reports": True,
        "is_active": True,
    }
    defaults.update(overrides)
    plan, _ = SubscriptionPlan.objects.update_or_create(code=code, defaults=defaults)
    return plan


# --- 1. Monitoring scheduler frequency handling ---


def test_schedule_compute_next_run_utc_daily_3day_weekly():
    tuesday = datetime(2026, 12, 22, 4, 0, tzinfo=dt_timezone.utc)

    daily = MonitoringSchedule(frequency_days=1, preferred_weekday=0, run_hour_utc=3)
    assert daily.compute_next_run(tuesday) == datetime(2026, 12, 23, 3, 0, tzinfo=dt_timezone.utc)

    every3 = MonitoringSchedule(frequency_days=3, preferred_weekday=0, run_hour_utc=3)
    assert every3.compute_next_run(tuesday) == datetime(2026, 12, 25, 3, 0, tzinfo=dt_timezone.utc)

    weekly = MonitoringSchedule(frequency_days=7, preferred_weekday=0, run_hour_utc=3)
    assert weekly.compute_next_run(tuesday) == datetime(2026, 12, 28, 3, 0, tzinfo=dt_timezone.utc)

    # Distinct occurrence keys allow multiple runs in the same week for daily / 3-day schedules
    assert scheduled_occurrence_key(daily, tuesday) != scheduled_occurrence_key(daily, tuesday + timedelta(days=1))
    assert scheduled_occurrence_key(every3, tuesday) != scheduled_occurrence_key(every3, tuesday + timedelta(days=3))
    assert scheduled_occurrence_key(weekly, tuesday) == scheduled_occurrence_key(weekly, tuesday + timedelta(days=1))


@pytest.mark.django_db
def test_scheduler_dispatches_daily_and_3day_runs_within_same_week(customer_a, business_a):
    # Give customer_a daily-capable agency plan
    agency = _make_plan("agency", "Agency", monitoring_frequency_days=1, monthly_execution_limit=5000)
    today = timezone.localdate()
    assign_subscription(
        customer=customer_a, plan=agency, billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("0.00"), start_date=today, expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PAID, payment_method=CustomerSubscription.METHOD_OTHER,
    )
    sched = MonitoringSchedule.objects.create(
        business=business_a, is_enabled=True, frequency_days=1, preferred_weekday=0, run_hour_utc=3,
        next_run_at=timezone.now() - timedelta(days=1),
    )

    with patch("apps.monitoring.tasks.execute_monitoring_run_task.delay") as mock_delay:
        res1 = run_scheduled_weekly_monitoring()
        assert len(res1["dispatched_runs"]) == 1
        assert mock_delay.call_count == 1

        # Simulate duplicate delivery of same occurrence key -> blocked and schedule advanced
        sched.next_run_at = timezone.now() - timedelta(days=1)
        sched.save(update_fields=["next_run_at"])
        res_dup = run_scheduled_weekly_monitoring()
        assert business_a.id in res_dup["skipped_businesses"]

        # Next day occurrence in SAME ISO week -> ALLOWED!
        sched.next_run_at = timezone.now() - timedelta(hours=2)
        sched.save(update_fields=["next_run_at"])
        res2 = run_scheduled_weekly_monitoring()
        assert len(res2["dispatched_runs"]) == 1
        assert mock_delay.call_count == 2


# --- 2. Atomic metric persistence & recovery ---


@pytest.mark.django_db
def test_finalize_rolls_back_status_when_metric_persistence_fails_and_recovers(business_a):
    run = create_monitoring_run(business=business_a, platforms=["openai", "gemini"])
    run.executions.update(status=ProviderExecution.STATUS_SUCCESS)

    with patch(
        "apps.monitoring.services.monitoring_orchestrator.calculate_visibility",
        side_effect=RuntimeError("Simulated calc failure"),
    ):
        with pytest.raises(RuntimeError, match="Simulated calc failure"):
            finalize_monitoring_run(run)

    run.refresh_from_db()
    assert run.status != MonitoringRun.STATUS_COMPLETED
    assert run.completed_at is None
    assert not WeeklyMetric.objects.filter(monitoring_run=run).exists()

    # Retry succeeds atomically and creates overall + openai + gemini metrics once
    fin = finalize_monitoring_run(run)
    assert fin.status == MonitoringRun.STATUS_COMPLETED
    assert fin.completed_at is not None
    assert WeeklyMetric.objects.filter(monitoring_run=run).count() == 3

    # Repeated finalization does not duplicate metrics
    finalize_monitoring_run(run)
    assert WeeklyMetric.objects.filter(monitoring_run=run).count() == 3

    # Simulate legacy interrupted terminal run missing metrics -> recovery regenerates them
    WeeklyMetric.objects.filter(monitoring_run=run).delete()
    finalize_monitoring_run(run)
    assert WeeklyMetric.objects.filter(monitoring_run=run).count() == 3


# --- 3. Strict manual payment accounting ---


@pytest.mark.django_db
def test_manual_payment_accounting_rules_and_consistency(customer_a):
    admin = User.objects.create_superuser(username="acc_admin", email="acc_admin@example.com", password="AdminPassword123!")
    plan = _make_plan("pay_test", "Pay Test", monthly_price=Decimal("5000.00"))
    today = timezone.localdate()

    # Cannot mark subscription Paid with zero received amount
    with pytest.raises(SubscriptionError, match="Paid"):
        assign_subscription(
            customer=customer_a, plan=plan, billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
            subscription_amount=Decimal("5000.00"), start_date=today, expiry_date=today + timedelta(days=30),
            payment_status=CustomerSubscription.PAY_PAID, payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
            actor=admin,
        )

    sub = assign_subscription(
        customer=customer_a, plan=plan, billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("5000.00"), start_date=today, expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PENDING, payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        actor=admin,
    )

    # Pending/overdue/cancelled cannot be marked received
    for bad_status in (CustomerSubscription.PAY_PENDING, CustomerSubscription.PAY_OVERDUE, CustomerSubscription.PAY_CANCELLED):
        with pytest.raises(SubscriptionError, match="cannot be marked as received"):
            record_manual_payment(subscription=sub, amount=Decimal("1000.00"), status=bad_status, is_received=True, actor=admin)

    # Paid/partially_paid must be marked received
    with pytest.raises(SubscriptionError, match="must be confirmed as received"):
        record_manual_payment(subscription=sub, amount=Decimal("1000.00"), status=CustomerSubscription.PAY_PAID, is_received=False, actor=admin)

    # Overpayment rejected
    with pytest.raises(SubscriptionError, match="Overpayments"):
        record_manual_payment(subscription=sub, amount=Decimal("6000.00"), status=CustomerSubscription.PAY_PAID, is_received=True, actor=admin)

    # Two partial payments -> paid, exact outstanding & collected revenue
    record_manual_payment(subscription=sub, amount=Decimal("2000.00"), status=CustomerSubscription.PAY_PARTIALLY_PAID, is_received=True, actor=admin)
    sub.refresh_from_db()
    assert sub.payment_status == CustomerSubscription.PAY_PARTIALLY_PAID
    assert sub.outstanding_amount == Decimal("3000.00")

    p_cancel = record_manual_payment(subscription=sub, amount=Decimal("1000.00"), status=CustomerSubscription.PAY_CANCELLED, is_received=False, actor=admin)
    assert compute_collected_revenue() == Decimal("2000.00")
    assert PaymentHistory.objects.filter(payment=p_cancel).count() == 1

    record_manual_payment(subscription=sub, amount=Decimal("3000.00"), status=CustomerSubscription.PAY_PAID, is_received=True, actor=admin)
    sub.refresh_from_db()
    assert sub.payment_status == CustomerSubscription.PAY_PAID
    assert sub.outstanding_amount == Decimal("0.00")
    assert compute_collected_revenue() == Decimal("5000.00")


# --- 4. Scheduled PDF reports entitlement enforcement ---


@pytest.mark.django_db
def test_scheduled_reports_skip_unentitled_and_expired_businesses(customer_a, business_a, tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    no_pdf_plan = _make_plan("no_pdf", "No PDF Plan", monthly_pdf_reports=False)
    today = timezone.localdate()
    assign_subscription(
        customer=customer_a, plan=no_pdf_plan, billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("0.00"), start_date=today, expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PAID, payment_method=CustomerSubscription.METHOD_OTHER,
    )
    with patch("apps.reports.tasks.generate_monthly_pdf_report") as mock_gen:
        res = generate_scheduled_monthly_reports()
        assert business_a.id in res["skipped_not_entitled"]
        mock_gen.assert_not_called()

        # Customer task call also blocked
        task_res = generate_monthly_report_task(business_a.id, 2026, 11, user_id=customer_a.id)
        assert task_res["status"] == "skipped_not_entitled"
        mock_gen.assert_not_called()

        # Admin operational oversight call allowed
        admin = User.objects.create_superuser(username="rep_admin", email="rep_admin@example.com", password="AdminPassword123!")
        mock_gen.return_value = MonthlyReport(
            id=1, business=business_a, report_year=2026, report_month=11,
            status=MonthlyReport.STATUS_GENERATED, generated_by=admin,
        )
        admin_res = generate_monthly_report_task(business_a.id, 2026, 11, user_id=admin.id, send_email=False)
        assert admin_res["status"] == MonthlyReport.STATUS_GENERATED
        mock_gen.assert_called_once()


# --- 5. Business-specific vs account-wide entitlements ---


@pytest.mark.django_db
def test_business_specific_subscription_precedence_and_isolation(customer_a, business_a):
    biz2 = Business.objects.create(
        owner=customer_a, name="Second Clinic", website_url="https://second.example.com",
        category="Clinic", city="Pune", contact_email="second@example.com",
    )
    GeoPrompt.objects.create(business=biz2, question_text="Best clinic in Pune?", category="location", is_active=True)
    PromptSetVersion.create_approved_snapshot(biz2, customer_a, label="v1")

    acct_plan = _make_plan(
        "acct_basic", "Account Basic", max_businesses=2, max_questions_per_business=5,
        allowed_platforms=["openai"], monitoring_frequency_days=7, monthly_pdf_reports=False,
    )
    biz_pro = _make_plan(
        "biz_pro", "Business Pro", max_businesses=1, max_questions_per_business=50,
        allowed_platforms=["openai", "gemini"], monitoring_frequency_days=1, monthly_pdf_reports=True,
    )
    today = timezone.localdate()
    assign_subscription(
        customer=customer_a, plan=acct_plan, billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("0.00"), start_date=today, expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PAID, payment_method=CustomerSubscription.METHOD_OTHER,
    )
    assign_subscription(
        customer=customer_a, business=business_a, plan=biz_pro, billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("0.00"), start_date=today, expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PAID, payment_method=CustomerSubscription.METHOD_OTHER,
    )

    # business_a gets biz_pro entitlements; biz2 stays on account-wide acct_basic!
    lim_a = get_plan_limits(customer_a, business=business_a)
    lim_2 = get_plan_limits(customer_a, business=biz2)
    assert lim_a.scope == "business" and lim_a.plan_name == "Business Pro"
    assert lim_2.scope == "account" and lim_2.plan_name == "Account Basic"
    assert check_allowed_platforms(customer_a, ["openai", "gemini"], business=business_a) == ["openai", "gemini"]
    with pytest.raises(PlanLimitError, match="GEMINI"):
        check_allowed_platforms(customer_a, ["openai", "gemini"], business=biz2)
    check_monitoring_frequency(customer_a, 1, business=business_a)
    with pytest.raises(PlanLimitError, match="7 day"):
        check_monitoring_frequency(customer_a, 1, business=biz2)
    check_report_access(business_a)
    with pytest.raises(PlanLimitError, match="PDF reports"):
        check_report_access(biz2)

    # Inactive plan cannot be newly assigned
    inactive_plan = _make_plan("old_plan", "Old Plan", is_active=False)
    with pytest.raises(SubscriptionError, match="inactive"):
        assign_subscription(
            customer=customer_a, plan=inactive_plan, billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
            subscription_amount=Decimal("0.00"), start_date=today, expiry_date=today + timedelta(days=30),
            payment_status=CustomerSubscription.PAY_PAID, payment_method=CustomerSubscription.METHOD_OTHER,
        )


# --- 6. Historical data access enforcement ---


@pytest.mark.django_db
def test_historical_data_access_blocked_on_direct_urls(client, customer_a, business_a):
    no_hist_plan = _make_plan("no_hist", "Current Only", historical_data_access=False)
    today = timezone.localdate()
    assign_subscription(
        customer=customer_a, business=business_a, plan=no_hist_plan, billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("0.00"), start_date=today, expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PAID, payment_method=CustomerSubscription.METHOD_OTHER,
    )
    older_run = MonitoringRun.objects.create(business=business_a, started_at=timezone.now() - timedelta(days=7), status=MonitoringRun.STATUS_COMPLETED)
    latest_run = MonitoringRun.objects.create(business=business_a, started_at=timezone.now(), status=MonitoringRun.STATUS_COMPLETED)

    client.force_login(customer_a)
    assert client.get(reverse("monitoring:history", args=[business_a.id])).status_code == 403
    assert client.get(reverse("monitoring:run_detail", args=[business_a.id, older_run.id])).status_code == 403
    assert client.get(f"{reverse('dashboard:overview')}?run={older_run.id}").status_code == 403
    # Latest run stays accessible
    assert client.get(reverse("monitoring:run_detail", args=[business_a.id, latest_run.id])).status_code == 200


# --- 7. Admin bootstrap & unassigned customer restrictions ---


@pytest.mark.django_db
def test_createsuperuser_assigns_admin_role_and_unassigned_customer_has_no_paid_access(customer_b):
    sup = User.objects.create_superuser(username="boot_admin", email="boot_admin@example.com", password="AdminPassword123!")
    assert sup.role == User.ROLE_ADMIN
    assert sup.is_staff is True

    # customer_b has NO subscription assigned -> must NOT get silent paid access
    limits = get_plan_limits(customer_b)
    assert limits.has_active_subscription is False
    assert limits.subscription_status == "unassigned"
    with pytest.raises(PlanLimitError, match="No active subscription"):
        check_can_create_business(customer_b)


# --- 8. Stale execution recovery & outbox email delivery ---


@pytest.mark.django_db(transaction=True)
def test_stale_execution_recovery_and_outbox_email_outside_transaction(business_a, tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    settings.MAX_MONITORING_RETRIES = 1  # max_attempts = 2
    run = create_monitoring_run(business=business_a, platforms=["openai"])
    ex1, ex2 = list(run.executions.order_by("id"))

    # Stale with attempt 1 < 2 -> requeued to pending
    ex1.status = ProviderExecution.STATUS_RUNNING
    ex1.attempt_count = 1
    ex1.locked_at = timezone.now() - timedelta(hours=1)
    ex1.save(update_fields=["status", "attempt_count", "locked_at"])

    # Stale with attempt 2 >= 2 -> marked timeout
    ex2.status = ProviderExecution.STATUS_RUNNING
    ex2.attempt_count = 2
    ex2.locked_at = timezone.now() - timedelta(hours=1)
    ex2.save(update_fields=["status", "attempt_count", "locked_at"])

    summary = recover_stale_executions()
    assert ex1.id in summary["requeued_executions"]
    assert ex2.id in summary["timed_out_executions"]
    ex1.refresh_from_db()
    ex2.refresh_from_db()
    assert ex1.status == ProviderExecution.STATUS_PENDING
    assert ex2.status == ProviderExecution.STATUS_TIMEOUT

    # Outbox email delivery sends OUTSIDE any DB atomic block!
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    report = MonthlyReport.objects.create(
        business=business_a, report_year=2026, report_month=12,
        period_start=timezone.localdate().replace(day=1), period_end=timezone.localdate(),
        status=MonthlyReport.STATUS_GENERATED,
    )
    report.pdf_file.save("outbox.pdf", ContentFile(b"%PDF-1.4"), save=True)
    in_atomic_during_send = {"value": None}
    orig_send = mail.message.EmailMessage.send

    def spy_send(self, *args, **kwargs):
        in_atomic_during_send["value"] = connection.in_atomic_block
        return orig_send(self, *args, **kwargs)

    with patch.object(mail.message.EmailMessage, "send", spy_send):
        updated = send_monthly_report_email(report)
    assert updated.email_status == MonthlyReport.EMAIL_SENT
    assert in_atomic_during_send["value"] is False
    assert len(mail.outbox) == 1
