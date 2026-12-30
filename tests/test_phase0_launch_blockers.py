"""Phase 0 tests: queue-unavailable safety, Request Access + activation links, and disabled OpenAI UI leaks."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import (
    AccessRequest,
    AccountActivationToken,
    User,
    hash_activation_token,
)
from apps.monitoring.models import AIProviderSetting, MonitoringRun, ProviderExecution
from apps.prompts.models import GeoPrompt
from apps.reports.services.report_builder import build_monthly_report_payload
from apps.subscriptions.credit_services import ensure_period_credit_grant
from apps.subscriptions.models import (
    CreditBalance,
    CustomerSubscription,
    ProviderCreditRate,
    SubscriptionPlan,
)
from apps.subscriptions.services import assign_subscription


def _setup_active_gemini_plan(user, *, credits=50):
    AIProviderSetting.objects.update_or_create(provider="gemini", defaults={"is_enabled": True})
    AIProviderSetting.objects.update_or_create(provider="openai", defaults={"is_enabled": False})
    plan, _ = SubscriptionPlan.objects.get_or_create(
        code="phase0_gemini",
        defaults={
            "name": "Phase0 Gemini",
            "monthly_price": Decimal("1999.00"),
            "annual_price": Decimal("19990.00"),
            "max_businesses": 5,
            "max_questions_per_business": 25,
            "allowed_platforms": ["gemini"],
            "monitoring_frequency_days": 7,
            "monthly_execution_limit": 200,
            "monthly_ai_answer_credits": credits,
            "historical_data_access": True,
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
        version_label="p0-test",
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
def test_queue_unavailable_does_not_run_sync_and_releases_credits(client, customer_a, business_a):
    _, _, bal = _setup_active_gemini_plan(customer_a, credits=20)
    GeoPrompt.objects.create(business=business_a, question_text="Best clinic in Hyderabad?", is_active=True)
    GeoPrompt.objects.create(business=business_a, question_text="Top diagnostics center nearby?", is_active=True)
    initial_avail = bal.available_credits

    client.force_login(customer_a)
    with patch("apps.monitoring.views.execute_monitoring_run_task.delay", side_effect=RuntimeError("Redis down")):
        resp = client.post(
            reverse("monitoring:start", args=[business_a.id]),
            {"platforms": ["gemini"]},
            follow=True,
        )

    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "queue is temporarily unavailable" in body.lower()
    assert "no credits were charged" in body.lower()

    run = MonitoringRun.objects.filter(business=business_a).order_by("-id").first()
    assert run is not None
    assert run.status == MonitoringRun.STATUS_FAILED
    expected_count = run.planned_executions
    assert expected_count >= 2
    assert run.executions.filter(status=ProviderExecution.STATUS_FAILED).count() == expected_count
    assert run.executions.filter(credit_status=ProviderExecution.CREDIT_RELEASED).count() == expected_count

    bal.refresh_from_db()
    assert bal.reserved_credits == Decimal("0.00")
    assert bal.available_credits == initial_avail


@pytest.mark.django_db
@override_settings(PUBLIC_REGISTRATION_ENABLED=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_request_access_admin_approve_hashed_token_and_activation_flow(client, admin_user):
    plan, _ = SubscriptionPlan.objects.get_or_create(
        code="onboarding_starter",
        defaults={
            "name": "Onboarding Starter",
            "monthly_price": Decimal("999.00"),
            "annual_price": Decimal("9990.00"),
            "max_businesses": 3,
            "max_questions_per_business": 20,
            "allowed_platforms": ["gemini"],
            "monitoring_frequency_days": 7,
            "monthly_execution_limit": 100,
            "monthly_ai_answer_credits": 50,
            "is_active": True,
        },
    )

    # /accounts/register/ redirects to /accounts/request-access/ when disabled
    reg = client.get(reverse("accounts:register"))
    assert reg.status_code == 302
    assert reg.url == reverse("accounts:request_access")

    # Submit public access request
    req_resp = client.post(
        reverse("accounts:request_access"),
        {
            "full_name": "Priya Nair",
            "email": "priya@northstardental.example",
            "business_name": "Northstar Dental",
            "website_url": "https://northstardental.example",
            "industry_category": "Dental Clinic",
            "city": "Kochi",
            "country": "India",
            "phone_number": "+919999999999",
            "notes": "Want to track Gemini mentions",
            "company_website_confirm": "",
        },
    )
    assert req_resp.status_code == 200
    assert "Access request received" in req_resp.content.decode("utf-8")
    access_req = AccessRequest.objects.get(email="priya@northstardental.example")
    assert access_req.status == AccessRequest.STATUS_PENDING

    # Admin approves request & assigns plan
    client.force_login(admin_user)
    mail.outbox.clear()
    approve_resp = client.post(
        reverse("admin_portal:access_request_approve", args=[access_req.id]),
        {"plan_id": plan.id, "billing_cycle": "monthly"},
    )
    assert approve_resp.status_code == 302
    access_req.refresh_from_db()
    assert access_req.status == AccessRequest.STATUS_APPROVED
    prov_user = access_req.provisioned_user
    assert prov_user is not None
    assert prov_user.is_active is False
    assert prov_user.role == User.ROLE_CUSTOMER
    assert not prov_user.has_usable_password()

    # Verify email contains activation link and NO password
    assert len(mail.outbox) == 1
    email_body = mail.outbox[0].body
    assert "/accounts/activate/" in email_body
    assert "password:" not in email_body.lower()

    # Extract raw token and verify ONLY its SHA-256 hash is stored
    token_line = next(line.strip() for line in email_body.splitlines() if "/accounts/activate/" in line)
    raw_token = token_line.rstrip("/").split("/")[-1]
    tok_obj = AccountActivationToken.objects.get(user=prov_user)
    assert tok_obj.token_hash == hash_activation_token(raw_token)
    assert raw_token not in tok_obj.token_hash

    client.logout()
    # Invalid token rejected
    assert client.get(reverse("accounts:activate_account", args=["bogus-token"])).status_code == 400

    # Valid activation sets password, activates user, logs in, redirects to enabled Create Business
    act_resp = client.post(
        reverse("accounts:activate_account", args=[raw_token]),
        {"new_password1": "Str0ng!Pass2026", "new_password2": "Str0ng!Pass2026"},
    )
    assert act_resp.status_code == 302
    assert act_resp.url == reverse("businesses:create")
    prov_user.refresh_from_db()
    assert prov_user.is_active is True
    access_req.refresh_from_db()
    assert access_req.status == AccessRequest.STATUS_ACTIVATED

    # Create Business page is immediately enabled (button not disabled)
    cb_html = client.get(reverse("businesses:create")).content.decode("utf-8")
    assert "Create Business</button>" in cb_html
    assert "disabled>Create Business</button>" not in cb_html

    # Replay of consumed token is rejected
    assert client.get(reverse("accounts:activate_account", args=[raw_token])).status_code == 400


@pytest.mark.django_db
def test_disabled_openai_hidden_from_customer_ui_and_report_disclaimer(client, customer_a, business_a):
    _setup_active_gemini_plan(customer_a, credits=20)
    client.force_login(customer_a)

    ov_html = client.get(reverse("dashboard:overview")).content.decode("utf-8")
    assert "across OpenAI" not in ov_html

    vis_comp = client.get(reverse("dashboard:visibility", args=[business_a.id]) + "?tab=competitors").content.decode("utf-8")
    assert "<th>OpenAI</th>" not in vis_comp

    vis_src = client.get(reverse("dashboard:visibility", args=[business_a.id]) + "?tab=sources").content.decode("utf-8")
    assert "OpenAI" not in vis_src

    cred_html = client.get(reverse("accounts:ai_credits")).content.decode("utf-8")
    assert ">OpenAI<" not in cred_html

    today = timezone.localdate()
    payload = build_monthly_report_payload(business_a, today.year, today.month)
    assert "OpenAI Responses API" not in payload["disclaimer"]
    assert payload["show_openai"] is False
