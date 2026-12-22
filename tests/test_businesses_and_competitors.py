"""Tests for business CRUD, services, aliases, URL validation, and competitor management."""
import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from apps.businesses.models import Business, Competitor
from apps.businesses.validators import validate_public_http_url


def test_public_url_validator_rejects_internal_targets():
    with pytest.raises(ValidationError):
        validate_public_http_url("http://127.0.0.1:8000")
    with pytest.raises(ValidationError):
        validate_public_http_url("http://localhost/admin")
    with pytest.raises(ValidationError):
        validate_public_http_url("ftp://example.com")
    # Valid public URL passes
    validate_public_http_url("https://www.deccanheartcare.in")


@pytest.mark.django_db
def test_business_and_competitor_crud(client, customer_a):
    from datetime import timedelta
    from decimal import Decimal
    from django.utils import timezone
    from apps.subscriptions.models import CustomerSubscription, SubscriptionPlan
    from apps.subscriptions.services import assign_subscription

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
            "historical_data_access": True,
            "competitor_analytics_enabled": True,
            "monthly_pdf_reports": True,
            "is_active": True,
        },
    )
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
    client.force_login(customer_a)
    resp = client.post(
        reverse("businesses:create"),
        {
            "name": "Pearl Dental Studio",
            "website_url": "https://www.pearldental.in",
            "category": "Dental Clinic",
            "description": "Cosmetic and implant dentistry in Bengaluru.",
            "country": "India",
            "state": "Karnataka",
            "city": "Bengaluru",
            "contact_email": "care@pearldental.in",
            "services_text": "Dental Implants, Root Canal",
            "aliases_text": "Pearl Dental, PDS Bengaluru",
            "is_active": "on",
        },
    )
    assert resp.status_code == 302
    biz = Business.objects.get(owner=customer_a, name="Pearl Dental Studio")
    assert biz.normalized_domain == "pearldental.in"
    assert biz.services.count() == 2
    assert biz.aliases.count() == 2

    # Add competitor
    comp_resp = client.post(
        reverse("businesses:competitor_create", args=[biz.id]),
        {
            "name": "Clove Dental",
            "website_url": "https://clovedental.in",
            "category": "Dental Clinic",
            "location": "Bengaluru",
            "alternative_names_text": "Clove Dental Clinics",
            "is_active": "on",
        },
    )
    assert comp_resp.status_code == 302
    comp = Competitor.objects.get(business=biz, name="Clove Dental")
    assert comp.normalized_domain == "clovedental.in"
    assert comp.alternative_names == ["Clove Dental Clinics"]
