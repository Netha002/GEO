"""Tests for customer registration, authorization, and strict multi-tenant data isolation."""
import pytest
from django.urls import reverse
from apps.businesses.models import Business


from django.test import override_settings


@pytest.mark.django_db
@override_settings(PUBLIC_REGISTRATION_ENABLED=True)
def test_customer_registration_creates_profile(client):
    resp = client.post(
        reverse("accounts:register"),
        {
            "username": "newfounder",
            "email": "founder@clinic.in",
            "first_name": "Rohan",
            "last_name": "Kulkarni",
            "company_name": "Kulkarni Clinics",
            "password1": "GeoSecurePass2026!",
            "password2": "GeoSecurePass2026!",
        },
    )
    assert resp.status_code == 302
    assert resp.url == reverse("businesses:create")


@pytest.mark.django_db
def test_unauthenticated_access_redirects_to_login(client, business_a):
    protected_urls = [
        reverse("dashboard:overview"),
        reverse("businesses:list"),
        reverse("businesses:detail", args=[business_a.id]),
        reverse("prompts:list", args=[business_a.id]),
        reverse("monitoring:execution", args=[business_a.id]),
        reverse("reports:list", args=[business_a.id]),
    ]
    for url in protected_urls:
        resp = client.get(url)
        assert resp.status_code == 302
        assert reverse("accounts:login") in resp.url


@pytest.mark.django_db
def test_tenant_data_isolation_blocks_cross_customer_access(client, customer_b, business_a):
    client.force_login(customer_b)

    # Tenant B cannot view, edit, delete, or trigger monitoring for Tenant A's business
    assert client.get(reverse("businesses:detail", args=[business_a.id])).status_code == 404
    assert client.get(reverse("businesses:edit", args=[business_a.id])).status_code == 404
    assert client.post(reverse("businesses:delete", args=[business_a.id])).status_code == 404
    assert client.get(reverse("prompts:list", args=[business_a.id])).status_code == 404
    assert client.post(reverse("monitoring:start", args=[business_a.id]), {"platforms": ["openai"]}).status_code == 404
    assert client.get(reverse("reports:list", args=[business_a.id])).status_code == 404
    assert Business.objects.filter(pk=business_a.id).exists()
