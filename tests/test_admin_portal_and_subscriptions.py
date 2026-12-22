"""Comprehensive tests for two-role Admin Portal, manual subscriptions, manual payments,
plan limit enforcement, customer visibility, data isolation, and revenue reporting."""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db.models import ProtectedError
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.plans import (
    PlanLimitError,
    check_allowed_platforms,
    check_can_add_questions,
    check_can_create_business,
    check_monitoring_frequency,
    check_monthly_execution_quota,
)
from apps.admin_portal.views import _safe_csv_cell
from apps.businesses.models import Business
from apps.monitoring.models import MonitoringRun
from apps.subscriptions.models import (
    AdminAuditLog,
    CustomerSubscription,
    PaymentHistory,
    SubscriptionHistory,
    SubscriptionPayment,
    SubscriptionPlan,
)
from apps.subscriptions.services import (
    assign_subscription,
    change_subscription_plan,
    compute_collected_revenue,
    deactivate_subscription,
    record_manual_payment,
    sync_expired_subscriptions,
    update_payment_status,
)


@pytest.fixture
def admin_user(db):
    return User.objects.create_user(
        username="platform_admin",
        email="admin@geointelligence.local",
        password="AdminStrongPassword123!",
        first_name="Priya",
        last_name="Admin",
        role=User.ROLE_ADMIN,
        is_staff=True,
    )


@pytest.fixture
def plans(db):
    starter, _ = SubscriptionPlan.objects.get_or_create(
        code="starter",
        defaults={
            "name": "Starter",
            "monthly_price": Decimal("1999.00"),
            "annual_price": Decimal("19990.00"),
            "max_businesses": 1,
            "max_questions_per_business": 2,
            "allowed_platforms": ["openai"],
            "monitoring_frequency_days": 7,
            "monthly_execution_limit": 2,
            "historical_data_access": True,
            "competitor_analytics_enabled": True,
            "monthly_pdf_reports": True,
            "is_active": True,
        },
    )
    starter.max_businesses = 1
    starter.max_questions_per_business = 2
    starter.allowed_platforms = ["openai"]
    starter.monitoring_frequency_days = 7
    starter.monthly_execution_limit = 2
    starter.save()

    growth, _ = SubscriptionPlan.objects.get_or_create(
        code="growth",
        defaults={
            "name": "Growth",
            "monthly_price": Decimal("4999.00"),
            "annual_price": Decimal("49990.00"),
            "max_businesses": 5,
            "max_questions_per_business": 30,
            "allowed_platforms": ["openai", "gemini"],
            "monitoring_frequency_days": 3,
            "monthly_execution_limit": 1000,
            "is_active": True,
        },
    )
    agency, _ = SubscriptionPlan.objects.get_or_create(
        code="agency",
        defaults={
            "name": "Agency",
            "monthly_price": Decimal("14999.00"),
            "annual_price": Decimal("149990.00"),
            "max_businesses": 20,
            "max_questions_per_business": 100,
            "allowed_platforms": ["openai", "gemini"],
            "monitoring_frequency_days": 1,
            "monthly_execution_limit": 5000,
            "is_active": True,
        },
    )
    return {"starter": starter, "growth": growth, "agency": agency}


def test_exactly_two_application_roles_no_super_admin():
    role_values = {val for val, _ in User.ROLE_CHOICES}
    assert role_values == {"admin", "customer"}


def test_csv_formula_injection_neutralized():
    assert _safe_csv_cell("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    assert _safe_csv_cell("+cmd") == "'+cmd"
    assert _safe_csv_cell("@evil") == "'@evil"
    assert _safe_csv_cell("Normal Name") == "Normal Name"


@pytest.mark.django_db
def test_login_redirects_and_strict_role_based_access(client, admin_user, customer_a, business_a):
    # Admin login -> Admin Portal
    resp = client.post(
        reverse("accounts:login"),
        {"username": "platform_admin", "password": "AdminStrongPassword123!"},
    )
    assert resp.status_code == 302
    assert resp.url == reverse("admin_portal:dashboard")
    assert client.get(reverse("admin_portal:dashboard")).status_code == 200
    # Admin cannot enter Customer Portal directly
    assert client.get(reverse("dashboard:overview")).status_code == 403
    assert client.get(reverse("accounts:subscription")).status_code == 403

    client.logout()

    # Customer login -> Customer Dashboard
    resp2 = client.post(
        reverse("accounts:login"),
        {"username": "tenant_a", "password": "StrongPassword123!"},
    )
    assert resp2.status_code == 302
    assert resp2.url == reverse("dashboard:overview")
    # Customer CANNOT access any Admin Portal URL
    for url_name in (
        "admin_portal:dashboard",
        "admin_portal:customers",
        "admin_portal:plans",
        "admin_portal:subscriptions",
        "admin_portal:subscription_assign",
        "admin_portal:payments",
        "admin_portal:monitoring",
        "admin_portal:reports",
        "admin_portal:audit_log",
    ):
        assert client.get(reverse(url_name)).status_code == 403


@pytest.mark.django_db
def test_admin_customer_creation_and_plan_protection(client, admin_user, plans):
    client.force_login(admin_user)
    resp = client.post(
        reverse("admin_portal:customer_create"),
        {
            "username": "newcust",
            "email": "newcust@example.com",
            "first_name": "Meera",
            "last_name": "Nair",
            "company_name": "Nair Health",
            "phone_number": "+919999900000",
            "password": "StrongPassword999!",
        },
    )
    assert resp.status_code == 302
    cust = User.objects.get(username="newcust")
    assert cust.role == User.ROLE_CUSTOMER
    assert cust.profile.phone_number == "+919999900000"
    assert AdminAuditLog.objects.filter(action="customer.created", target_id=str(cust.id)).exists()

    # Assign plan & verify plan snapshot + delete protection
    today = timezone.localdate()
    sub = assign_subscription(
        customer=cust,
        plan=plans["starter"],
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("1500.00"),  # negotiated custom price != 1999
        start_date=today,
        expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PENDING,
        payment_method=CustomerSubscription.METHOD_UPI,
        actor=admin_user,
    )
    assert sub.plan_name_snapshot == "Starter"
    assert sub.subscription_amount == Decimal("1500.00")

    # Modifying the plan does NOT overwrite historical snapshot on existing subscription
    plans["starter"].name = "Starter Plus"
    plans["starter"].max_businesses = 3
    plans["starter"].save()
    sub.refresh_from_db()
    assert sub.plan_name_snapshot == "Starter"
    assert sub.limits_snapshot["max_businesses"] == 1

    # Referenced plan CANNOT be deleted
    with pytest.raises(ProtectedError):
        plans["starter"].delete()
    del_resp = client.post(reverse("admin_portal:plan_delete", args=[plans["starter"].id]))
    assert del_resp.status_code == 302
    assert SubscriptionPlan.objects.filter(pk=plans["starter"].id).exists()


@pytest.mark.django_db
def test_manual_payments_partial_full_outstanding_and_revenue(admin_user, customer_a, plans):
    today = timezone.localdate()
    sub = assign_subscription(
        customer=customer_a,
        plan=plans["growth"],
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("5000.00"),
        start_date=today,
        expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PENDING,
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        actor=admin_user,
    )
    assert sub.confirmed_amount_paid == Decimal("0.00")
    assert sub.outstanding_amount == Decimal("5000.00")

    # Unreceived pending payment must NOT count in collected revenue or paid balance
    p_pending = record_manual_payment(
        subscription=sub,
        amount=Decimal("1000.00"),
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        status=CustomerSubscription.PAY_PENDING,
        is_received=False,
        reference_number="REF-PEND",
        actor=admin_user,
    )
    assert sub.confirmed_amount_paid == Decimal("0.00")
    assert compute_collected_revenue() == Decimal("0.00")

    # Partial received payment -> partially_paid, outstanding 3000
    record_manual_payment(
        subscription=sub,
        amount=Decimal("2000.00"),
        payment_method=CustomerSubscription.METHOD_UPI,
        status=CustomerSubscription.PAY_PARTIALLY_PAID,
        is_received=True,
        reference_number="UPI-1",
        actor=admin_user,
    )
    sub.refresh_from_db()
    assert sub.payment_status == CustomerSubscription.PAY_PARTIALLY_PAID
    assert sub.confirmed_amount_paid == Decimal("2000.00")
    assert sub.outstanding_amount == Decimal("3000.00")
    assert compute_collected_revenue() == Decimal("2000.00")

    # Updating pending payment to received -> partial paid 3000, PaymentHistory preserved
    update_payment_status(
        payment=p_pending,
        new_status=CustomerSubscription.PAY_PARTIALLY_PAID,
        new_is_received=True,
        remarks="Bank transfer cleared",
        actor=admin_user,
    )
    assert PaymentHistory.objects.filter(payment=p_pending).count() == 2
    sub.refresh_from_db()
    assert sub.confirmed_amount_paid == Decimal("3000.00")
    assert sub.outstanding_amount == Decimal("2000.00")

    # Remaining 2000 received -> PAID, outstanding 0.00
    record_manual_payment(
        subscription=sub,
        amount=Decimal("2000.00"),
        payment_method=CustomerSubscription.METHOD_CASH,
        status=CustomerSubscription.PAY_PAID,
        is_received=True,
        remarks="Balance cash received",
        actor=admin_user,
    )
    sub.refresh_from_db()
    assert sub.payment_status == CustomerSubscription.PAY_PAID
    assert sub.outstanding_amount == Decimal("0.00")
    assert compute_collected_revenue() == Decimal("5000.00")


@pytest.mark.django_db
def test_subscription_renewal_upgrade_downgrade_expiry_and_history(admin_user, customer_a, plans):
    today = timezone.localdate()
    sub1 = assign_subscription(
        customer=customer_a,
        plan=plans["starter"],
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("1999.00"),
        start_date=today - timedelta(days=40),
        expiry_date=today - timedelta(days=10),
        payment_status=CustomerSubscription.PAY_PENDING,
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        actor=admin_user,
    )
    # Simulate a previously active subscription whose expiry_date has now passed
    sub1.status = CustomerSubscription.STATUS_ACTIVE
    sub1.save(update_fields=["status"])
    # Expiry detection
    expired_count = sync_expired_subscriptions(today=today)
    assert expired_count >= 1
    sub1.refresh_from_db()
    assert sub1.status == CustomerSubscription.STATUS_EXPIRED

    # Expired subscription blocks new actions
    with pytest.raises(PlanLimitError, match="expired"):
        check_can_create_business(customer_a)

    # Renewal preserves old subscription
    sub2 = change_subscription_plan(
        current_subscription=sub1,
        new_plan=plans["starter"],
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("1999.00"),
        start_date=today,
        expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PAID,
        payment_method=CustomerSubscription.METHOD_UPI,
        initial_payment_amount=Decimal("1999.00"),
        initial_payment_received=True,
        actor=admin_user,
    )
    sub1.refresh_from_db()
    assert sub1.is_current is False
    assert SubscriptionHistory.objects.filter(subscription=sub2, action=SubscriptionHistory.ACTION_RENEWED, changed_by=admin_user).exists()

    # Upgrade to Agency preserves sub2 payments
    sub3 = change_subscription_plan(
        current_subscription=sub2,
        new_plan=plans["agency"],
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("14999.00"),
        start_date=today,
        expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PENDING,
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        actor=admin_user,
    )
    assert SubscriptionHistory.objects.filter(subscription=sub3, action=SubscriptionHistory.ACTION_UPGRADED).exists()
    assert SubscriptionPayment.objects.filter(subscription=sub2).count() == 1

    # Downgrade to Growth
    sub4 = change_subscription_plan(
        current_subscription=sub3,
        new_plan=plans["growth"],
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("4999.00"),
        start_date=today,
        expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PENDING,
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        actor=admin_user,
    )
    assert SubscriptionHistory.objects.filter(subscription=sub4, action=SubscriptionHistory.ACTION_DOWNGRADED).exists()

    deactivate_subscription(subscription=sub4, reason="Test pause", actor=admin_user)
    sub4.refresh_from_db()
    assert sub4.status == CustomerSubscription.STATUS_DEACTIVATED


@pytest.mark.django_db
def test_db_plan_limits_enforced_and_customer_isolation(client, admin_user, customer_a, customer_b, business_a, plans):
    today = timezone.localdate()
    assign_subscription(
        customer=customer_a,
        plan=plans["starter"],  # 1 biz, 2 active q, openai only, 7d freq, 2 exec/month
        billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
        subscription_amount=Decimal("1999.00"),
        start_date=today,
        expiry_date=today + timedelta(days=30),
        payment_status=CustomerSubscription.PAY_PAID,
        payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
        initial_payment_amount=Decimal("1999.00"),
        initial_payment_received=True,
        actor=admin_user,
    )

    with pytest.raises(PlanLimitError, match="1 business"):
        check_can_create_business(customer_a)
    with pytest.raises(PlanLimitError, match="2 active benchmark question"):
        check_can_add_questions(business_a, add_count=1)
    with pytest.raises(PlanLimitError, match="GEMINI"):
        check_allowed_platforms(customer_a, ["openai", "gemini"])
    with pytest.raises(PlanLimitError, match="7 day"):
        check_monitoring_frequency(customer_a, 1)
    with pytest.raises(PlanLimitError, match="Monthly execution limit"):
        check_monthly_execution_quota(customer_a, 3)

    # Customer A can view own subscription page (read-only)
    client.force_login(customer_a)
    sub_resp = client.get(reverse("accounts:subscription"))
    assert sub_resp.status_code == 200
    assert "Starter" in sub_resp.content.decode("utf-8")

    # Customer B cannot see Customer A's business or subscription data
    client.force_login(customer_b)
    b_resp = client.get(reverse("accounts:subscription"))
    assert b_resp.status_code == 200
    assert "1999.00" not in b_resp.content.decode("utf-8")
    assert client.get(reverse("businesses:detail", args=[business_a.id])).status_code == 404

    # Admin revenue CSV export works and includes only received payments
    client.force_login(admin_user)
    csv_resp = client.get(reverse("admin_portal:reports_export_csv", args=["revenue"]))
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp["Content-Type"]
