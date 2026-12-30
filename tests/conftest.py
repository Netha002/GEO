"""Shared pytest fixtures for GEO Intelligence Platform."""
from datetime import timedelta
from decimal import Decimal
import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.businesses.models import BrandAlias, Business, BusinessService, Competitor
from apps.prompts.models import GeoPrompt, PromptSetVersion
from apps.subscriptions.models import CustomerSubscription, ProviderCreditRate, SubscriptionPlan
from apps.subscriptions.services import assign_subscription

User = get_user_model()


@pytest.fixture
def customer_a(db):
    return User.objects.create_user(
        username="tenant_a",
        email="a@example.com",
        password="StrongPassword123!",
        first_name="Aarav",
    )


@pytest.fixture
def customer_b(db):
    return User.objects.create_user(
        username="tenant_b",
        email="b@example.com",
        password="StrongPassword123!",
        first_name="Diya",
    )


@pytest.fixture
def business_a(customer_a):
    from datetime import date

    for prov, model, ver, cr in (
        ("openai", "gpt-4o-mini-mock", "v1-sample-mock", Decimal("2.00")),
        ("gemini", "gemini-2.5-flash-mock", "v1-sample-mock", Decimal("1.00")),
        ("openai", "gpt-4o-mini", "v1-sample", Decimal("2.00")),
        ("gemini", "gemini-2.5-flash", "v1-sample", Decimal("1.00")),
    ):
        ProviderCreditRate.objects.get_or_create(
            provider=prov,
            model=model,
            operation_type=ProviderCreditRate.OP_ANSWER,
            search_mode=ProviderCreditRate.SEARCH_ENABLED,
            version_label=ver,
            defaults={
                "credits_per_unit": cr,
                "effective_from": date(2026, 1, 1),
                "is_active": True,
                "is_placeholder": True,
            },
        )
    growth_plan, _ = SubscriptionPlan.objects.get_or_create(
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
            "monthly_ai_answer_credits": 1000,
            "historical_data_access": True,
            "competitor_analytics_enabled": True,
            "monthly_pdf_reports": True,
            "is_active": True,
        },
    )
    if not customer_a.subscriptions.filter(is_current=True, business__isnull=True).exists():
        today = timezone.localdate()
        assign_subscription(
            customer=customer_a,
            plan=growth_plan,
            billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
            subscription_amount=Decimal("4999.00"),
            start_date=today,
            expiry_date=today + timedelta(days=30),
            payment_status=CustomerSubscription.PAY_PAID,
            payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
            initial_payment_amount=Decimal("4999.00"),
            initial_payment_received=True,
        )
    biz = Business.objects.create(
        owner=customer_a,
        name="Deccan Heart & Multispeciality Hospital",
        website_url="https://www.deccanheartcare.in",
        category="Multispeciality Hospital",
        description="Cardiology and orthopaedics tertiary hospital in Hyderabad.",
        country="India",
        state="Telangana",
        city="Hyderabad",
        contact_email="info@deccanheartcare.in",
    )
    BusinessService.objects.create(business=biz, name="Cardiology")
    BusinessService.objects.create(business=biz, name="Orthopaedics")
    BrandAlias.objects.create(business=biz, alias_name="Deccan Heart Care")
    Competitor.objects.create(
        business=biz,
        name="Apollo Hospitals Hyderabad",
        website_url="https://www.apollohospitals.com",
        category="Multispeciality Hospital",
        location="Hyderabad",
        alternative_names=["Apollo Hospitals"],
    )
    Competitor.objects.create(
        business=biz,
        name="Yashoda Hospitals",
        website_url="https://www.yashodahospitals.com",
        category="Multispeciality Hospital",
        location="Hyderabad",
        alternative_names=["Yashoda Hospital"],
    )
    GeoPrompt.objects.create(
        business=biz,
        question_text="Which are the best cardiology hospitals in Hyderabad?",
        category="service",
        is_active=True,
    )
    GeoPrompt.objects.create(
        business=biz,
        question_text="Which hospitals provide affordable orthopaedic treatment in Hyderabad?",
        category="commercial",
        is_active=True,
    )
    PromptSetVersion.create_approved_snapshot(biz, customer_a, label="v1 Test")
    return biz
