"""Focused regression tests for GET read-only stability, scheduled credit task,
rate limiting, simplified Customer navigation, and non-technical recommendations."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.businesses.models import Business
from apps.monitoring.models import MonitoringSchedule
from apps.monitoring.services.visibility_engine import (
    ExecutionRecord,
    calculate_visibility,
)
from apps.monitoring.tasks import reconcile_credit_periods_and_balances
from apps.prompts.models import GeoPrompt, PromptSetVersion
from apps.reports.services.report_builder import _derive_factual_opportunities
from apps.subscriptions.models import (
    CreditBalance,
    CreditTransaction,
    CustomerSubscription,
    SubscriptionPlan,
)


def _setup_raw_active_sub(username="ro_cust"):
    """Create customer, business (no MonitoringSchedule), and active sub (no CreditBalance)."""
    user = User.objects.create_user(
        username=username,
        email=f"{username}@example.test",
        password="StrongPassword2026!",
        first_name="Priya",
        role=User.ROLE_CUSTOMER,
    )
    plan = SubscriptionPlan.objects.create(
        code=f"ro_plan_{username}",
        name=f"RO Plan {username}",
        monthly_price=Decimal("1000.00"),
        annual_price=Decimal("10000.00"),
        max_businesses=5,
        max_questions_per_business=20,
        allowed_platforms=["openai", "gemini"],
        monitoring_frequency_days=1,
        monthly_execution_limit=200,
        monthly_ai_answer_credits=100,
        is_active=True,
    )
    today = timezone.localdate()
    sub = CustomerSubscription.objects.create(
        customer=user,
        plan=plan,
        start_date=today,
        expiry_date=today + timedelta(days=29),
        status=CustomerSubscription.STATUS_ACTIVE,
        payment_status=CustomerSubscription.PAY_PENDING,
        is_current=True,
    )
    biz = Business.objects.create(
        owner=user,
        name=f"RO Clinic {username}",
        website_url=f"https://{username}.example.com",
        category="Clinic",
        city="Pune",
        country="India",
        contact_email=f"{username}@example.test",
    )
    GeoPrompt.objects.create(
        business=biz,
        question_text=f"Best clinic in Pune for {username}?",
        category="service",
        is_active=True,
    )
    PromptSetVersion.create_approved_snapshot(biz, user, label="v1")
    return user, biz, sub


@pytest.fixture(autouse=True)
def _clear_rate_limit_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.mark.django_db
def test_get_views_do_not_write_credit_schedule_or_expiry_records():
    admin = User.objects.create_user(
        username="ro_admin", email="ro_admin@example.test", password="AdminPassword2026!", role=User.ROLE_ADMIN, is_staff=True
    )
    cust, biz, sub = _setup_raw_active_sub("nogetwrite")
    # Also create a past-expiry active subscription to ensure Admin GET does not expire it in-place
    today = timezone.localdate()
    expired_cand = CustomerSubscription.objects.create(
        customer=cust,
        scope=CustomerSubscription.SCOPE_BUSINESS,
        business=biz,
        plan=sub.plan,
        start_date=today - timedelta(days=40),
        expiry_date=today - timedelta(days=5),
        status=CustomerSubscription.STATUS_ACTIVE,
        payment_status=CustomerSubscription.PAY_PENDING,
        is_current=False,
    )

    c = Client()
    c.force_login(admin)
    for url in (
        reverse("admin_portal:dashboard"),
        reverse("admin_portal:customers"),
        reverse("admin_portal:customer_detail", args=[cust.id]),
        reverse("admin_portal:subscriptions"),
        reverse("admin_portal:ai_credits"),
        reverse("admin_portal:ai_credits_customers"),
    ):
        assert c.get(url).status_code == 200

    c.force_login(cust)
    for url in (
        reverse("accounts:ai_credits"),
        reverse("accounts:subscription"),
        reverse("dashboard:visibility", args=[biz.id]) + "?tab=schedule",
    ):
        resp = c.get(url)
        assert resp.status_code == 200
    assert c.get(reverse("accounts:ai_usage")).status_code == 302

    # Zero GET-time database mutations!
    assert CreditBalance.objects.count() == 0
    assert CreditTransaction.objects.count() == 0
    assert MonitoringSchedule.objects.filter(business=biz).count() == 0
    expired_cand.refresh_from_db()
    assert expired_cand.status == CustomerSubscription.STATUS_ACTIVE

    # Scheduled Celery reconciliation task handles expiry & idempotent grants cleanly
    res1 = reconcile_credit_periods_and_balances()
    assert res1["expired_subscriptions"] == 1
    assert res1["active_period_balances_verified"] == 1
    expired_cand.refresh_from_db()
    assert expired_cand.status == CustomerSubscription.STATUS_EXPIRED
    assert CreditBalance.objects.filter(subscription=sub).count() == 1
    assert CreditTransaction.objects.filter(
        subscription=sub, transaction_type=CreditTransaction.TX_MONTHLY_GRANT
    ).count() == 1

    # Idempotent on repeat run
    res2 = reconcile_credit_periods_and_balances()
    assert res2["expired_subscriptions"] == 0
    assert CreditTransaction.objects.filter(
        subscription=sub, transaction_type=CreditTransaction.TX_MONTHLY_GRANT
    ).count() == 1


@pytest.mark.django_db
def test_rate_limiting_login_register_qgen_and_monitoring():
    cust, biz, _ = _setup_raw_active_sub("rlcust")
    c = Client()

    # 1. Failed password attempts trigger 429 on 11th attempt
    for _ in range(10):
        resp = c.post(reverse("accounts:login"), {"username": "rlcust", "password": "WrongPassword!"})
        assert resp.status_code == 200
    blocked = c.post(reverse("accounts:login"), {"username": "rlcust", "password": "WrongPassword!"})
    assert blocked.status_code == 429
    assert "Retry-After" in blocked

    # 2. Successful login resets failed counter (after cache clear simulates fresh user)
    cache.clear()
    c.post(reverse("accounts:login"), {"username": "rlcust", "password": "WrongPassword!"})
    ok_login = c.post(reverse("accounts:login"), {"username": "rlcust", "password": "StrongPassword2026!"})
    assert ok_login.status_code == 302

    # 3. Request Access rate limit (10/hour per IP) — logout first so view accepts public POSTs
    c.logout()
    cache.clear()
    for i in range(10):
        r = c.post(reverse("accounts:request_access"), {"full_name": f"Bad {i}", "email": "not-an-email"})
        assert r.status_code == 200
    reg_blocked = c.post(reverse("accounts:request_access"), {"full_name": "Bad 11", "email": "not-an-email"})
    assert reg_blocked.status_code == 429

    # 4. AI-assisted question generation limit (15/hour per user)
    cache.clear()
    c.force_login(cust)
    for _ in range(15):
        r = c.post(reverse("prompts:generate", args=[biz.id]), {"mode": "ai_assisted", "count": 10})
        assert r.status_code == 302
    r_block = c.post(reverse("prompts:generate", args=[biz.id]), {"mode": "ai_assisted", "count": 10}, follow=True)
    assert "Too many AI-assisted question generation requests" in r_block.content.decode()

    # 5. Monitoring trigger limit (10/10min per business) — uses default-enabled Gemini
    cache.clear()
    from unittest.mock import patch as _patch
    with _patch("apps.monitoring.views.execute_monitoring_run_task.delay"):
        for _ in range(10):
            r = c.post(reverse("monitoring:start", args=[biz.id]), {"platforms": ["gemini"]})
            assert r.status_code == 302
        m_block = c.post(reverse("monitoring:start", args=[biz.id]), {"platforms": ["gemini"]}, follow=True)
        assert "Too many monitoring runs started recently" in m_block.content.decode()


@pytest.mark.django_db
def test_simplified_customer_nav_and_plain_english_recommendations():
    cust, biz, _ = _setup_raw_active_sub("navcust")
    c = Client()
    c.force_login(cust)

    cr_resp = c.get(reverse("accounts:ai_credits"))
    assert cr_resp.status_code == 200
    cr_body = cr_resp.content.decode()
    assert "Plan &amp; Credits" in cr_body
    assert "Plan &amp; Payments" in cr_body
    assert "AI Answer Credits" in cr_body
    # Standalone Detailed Activity / AI Usage removed from Customer Portal
    assert "Detailed Activity" not in cr_body
    assert "></i> AI Usage" not in cr_body

    usage_resp = c.get(reverse("accounts:ai_usage"))
    assert usage_resp.status_code == 302
    assert usage_resp.url == reverse("accounts:ai_credits")

    # Verify non-technical, non-guaranteed recommendations
    records = [
        ExecutionRecord(
            execution_id=1,
            prompt_id=1,
            prompt_text="Best clinic in Pune?",
            platform="openai",
            status="success",
            search_executed=True,
            business_mentioned=True,
            business_recommended=False,
            business_sentiment="neutral",
            customer_domain_cited=False,
            competitor_mentions={"Other Clinic"},
            competitor_recommendations={"Other Clinic"},
            cited_urls=[{"url": "https://practo.com/pune", "domain": "practo.com", "title": "Practo", "classification": "external", "source_type": "url_citation", "has_supporting_segment": False}],
        ),
        ExecutionRecord(
            execution_id=2,
            prompt_id=1,
            prompt_text="Best clinic in Pune?",
            platform="gemini",
            status="success",
            search_executed=True,
            business_mentioned=False,
            business_recommended=False,
            business_sentiment="",
            customer_domain_cited=False,
            competitor_mentions={"Other Clinic"},
            competitor_recommendations={"Other Clinic"},
            cited_urls=[],
        ),
    ]
    vis = calculate_visibility(records, tracked_competitors=["Other Clinic"])
    recs = _derive_factual_opportunities(
        business=biz,
        visibility=vis,
        missing_questions=[{"question": "Affordable clinic in Pune?"}],
        oa_bucket=vis.by_platform.get("openai"),
        gm_bucket=vis.by_platform.get("gemini"),
    )
    joined = " ".join(recs).lower()
    assert "crawlable" not in joined
    assert "faq markup" not in joined
    assert "percentage points" not in joined
    assert "will rank" not in joined
    assert "not guaranteed" in joined
