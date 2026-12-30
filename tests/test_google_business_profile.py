"""Comprehensive mock-based regression & security tests for Google Business Profile integration."""
from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

import pytest
from django.urls import reverse

from apps.businesses.models import Business
from apps.google_integrations.models import (
    BusinessProfileDailyMetric,
    BusinessProfileKeywordMetric,
    BusinessProfileLocationMapping,
    GoogleIntegrationAuditLog,
    GoogleIntegrationConfig,
    GoogleOAuthConnection,
    GoogleSyncLog,
)
from apps.google_integrations.services.gbp_sync_service import (
    compute_profile_completeness,
    connect_business_gbp_location,
    get_gbp_dashboard_summary,
    sync_business_gbp,
)
from apps.subscriptions.models import CreditBalance, CreditTransaction
from integrations.google_business_profile import (
    SUPPORTED_DAILY_METRICS,
    fetch_multi_daily_metrics,
    list_monthly_search_keywords,
)
from integrations.google_oauth import GBP_SCOPE, GoogleServiceUnavailableError


def _make_gbp_config(*, approved=True, enabled=True):
    cfg, _ = GoogleIntegrationConfig.objects.get_or_create(pk=1)
    cfg.gbp_enabled = enabled
    cfg.gbp_approval_status = (
        GoogleIntegrationConfig.APPROVAL_APPROVED if approved else GoogleIntegrationConfig.APPROVAL_PENDING
    )
    cfg.oauth_client_id = "test-client-id.apps.googleusercontent.com"
    cfg.set_client_secret("GOCSPX-test-secret-value-gbp")
    cfg.save()
    return cfg


def _make_gbp_conn(customer):
    conn = GoogleOAuthConnection(
        customer=customer,
        service_type=GoogleOAuthConnection.SERVICE_GBP,
        account_label="gbp@example.com",
        granted_scopes=[GBP_SCOPE],
        status=GoogleOAuthConnection.STATUS_CONNECTED,
    )
    conn.set_tokens(
        access_token="ya29.gbp-access-secret",
        refresh_token="1//gbp-refresh-secret",
        expires_in=3600,
    )
    conn.save()
    return conn


def _sample_location(loc_id="12345", title="Deccan Heart & Multispeciality Hospital"):
    return {
        "name": f"locations/{loc_id}",
        "title": title,
        "categories": {
            "primaryCategory": {"displayName": "Hospital"},
            "additionalCategories": [{"displayName": "Cardiologist"}],
        },
        "storefrontAddress": {
            "addressLines": ["100 Jubilee Hills"],
            "locality": "Hyderabad",
            "administrativeArea": "Telangana",
            "postalCode": "500033",
            "regionCode": "IN",
        },
        "phoneNumbers": {"primaryPhone": "+91 40 1234 5678"},
        "websiteUri": "https://www.deccanheartcare.in",
        "regularHours": {"periods": [{"openDay": "MONDAY", "openTime": {"hours": 9}}]},
        "profile": {"description": "Tertiary cardiology and orthopaedics hospital."},
        "serviceItems": [{"freeFormServiceItem": {"label": {"displayName": "Cardiology"}}}],
    }


@pytest.mark.django_db
def test_gbp_pending_approval_blocks_live_oauth(client, customer_a, business_a):
    _make_gbp_config(approved=False, enabled=False)
    client.force_login(customer_a)

    page = client.get(reverse("google_integrations:connections", args=[business_a.id]))
    assert page.status_code == 200
    html = page.content.decode()
    assert "Approval Pending" in html
    assert "business.manage" in html
    assert "read-only" in html.lower()

    resp = client.post(
        reverse("google_integrations:oauth_start", args=["gbp", business_a.id]),
        {"business_id": business_a.id},
    )
    assert resp.status_code == 302
    assert reverse("google_integrations:connections", args=[business_a.id]) in resp["Location"]
    assert GoogleOAuthConnection.objects.filter(customer=customer_a, service_type="gbp").count() == 0


@pytest.mark.django_db
def test_gbp_multiple_locations_and_invalid_mapping_rejected(customer_a, customer_b, business_a):
    _make_gbp_config(approved=True, enabled=True)
    conn = _make_gbp_conn(customer_a)
    biz_a2 = Business.objects.create(
        owner=customer_a,
        name="Deccan Heart Branch 2",
        website_url="https://www.deccanheartcare.in/branch2",
        category="Hospital",
        country="India",
        city="Secunderabad",
        contact_email="branch2@deccanheartcare.in",
    )

    accounts = [{"name": "accounts/111", "accountName": "Deccan Group"}]
    locations = [_sample_location("12345", "Branch 1"), _sample_location("67890", "Branch 2")]

    with patch("apps.google_integrations.services.gbp_sync_service.list_accounts", return_value=accounts), \
         patch("apps.google_integrations.services.gbp_sync_service.list_locations", return_value=locations):
        # Invalid location rejected
        with pytest.raises(ValueError, match="not authorized"):
            connect_business_gbp_location(
                customer=customer_a,
                business=business_a,
                connection=conn,
                account_name="accounts/111",
                location_name="locations/99999",
            )
        # Cross-tenant blocked
        with pytest.raises(PermissionError):
            connect_business_gbp_location(
                customer=customer_b,
                business=business_a,
                connection=conn,
                account_name="accounts/111",
                location_name="locations/12345",
            )
        m1 = connect_business_gbp_location(
            customer=customer_a,
            business=business_a,
            connection=conn,
            account_name="accounts/111",
            location_name="locations/12345",
        )
        m2 = connect_business_gbp_location(
            customer=customer_a,
            business=biz_a2,
            connection=conn,
            account_name="accounts/111",
            location_name="locations/67890",
        )

    assert m1.location_name == "locations/12345"
    assert m2.location_name == "locations/67890"
    assert m1.completeness_score == 100.0


@pytest.mark.django_db
def test_gbp_client_uses_read_only_get_and_preserves_none_vs_zero():
    assert "BUSINESS_CONVERSATIONS" not in SUPPORTED_DAILY_METRICS

    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "multiDailyMetricTimeSeries": [
            {
                "dailyMetricTimeSeries": [
                    {
                        "dailyMetric": "WEBSITE_CLICKS",
                        "timeSeries": {
                            "datedValues": [
                                {"date": {"year": 2026, "month": 12, "day": 1}, "value": "0"},
                                {"date": {"year": 2026, "month": 12, "day": 2}},  # omitted => None
                            ]
                        },
                    },
                    {
                        "dailyMetric": "BUSINESS_CONVERSATIONS",  # deprecated — must be ignored
                        "timeSeries": {"datedValues": [{"date": {"year": 2026, "month": 12, "day": 1}, "value": "9"}]},
                    },
                ]
            }
        ]
    }
    with patch("integrations.google_business_profile.requests.get", return_value=resp) as mock_get:
        rows = fetch_multi_daily_metrics(
            "tok", "locations/12345", start_date=date(2026, 12, 1), end_date=date(2026, 12, 2)
        )
    assert "fetchMultiDailyMetricsTimeSeries" in mock_get.call_args.args[0]
    assert len(rows) == 2
    assert rows[0]["value"] == 0
    assert rows[1]["value"] is None

    kw_resp = MagicMock()
    kw_resp.status_code = 200
    kw_resp.json.return_value = {
        "searchKeywordsCounts": [
            {"searchKeyword": "heart hospital hyderabad", "insightsValue": {"value": "140"}},
            {"searchKeyword": "cardiology clinic near me", "insightsValue": {"threshold": "15"}},
        ]
    }
    with patch("integrations.google_business_profile.requests.get", return_value=kw_resp):
        kws = list_monthly_search_keywords(
            "tok", "locations/12345", start_year=2026, start_month=12, end_year=2026, end_month=12
        )
    assert kws[0]["impressions_value"] == 140
    assert kws[1]["impressions_value"] is None
    assert kws[1]["impressions_threshold"] == 15


@pytest.mark.django_db
def test_gbp_sync_partial_zero_credits_and_missing_vs_zero_summary(customer_a, business_a):
    _make_gbp_config(approved=True, enabled=True)
    conn = _make_gbp_conn(customer_a)
    mapping = BusinessProfileLocationMapping.objects.create(
        business=business_a,
        connection=conn,
        account_name="accounts/111",
        location_name="locations/12345",
        location_title="Deccan Heart Hospital",
    )

    credits_before = list(CreditBalance.objects.filter(customer=customer_a).values_list("available_credits", flat=True))
    tx_before = CreditTransaction.objects.filter(customer=customer_a).count()

    metric_rows = [
        {"metric_type": "BUSINESS_IMPRESSIONS_DESKTOP_SEARCH", "date": date(2026, 12, 1), "value": 120},
        {"metric_type": "WEBSITE_CLICKS", "date": date(2026, 12, 1), "value": 0},
        {"metric_type": "CALL_CLICKS", "date": date(2026, 12, 1), "value": None},
    ]
    with patch("apps.google_integrations.services.gbp_sync_service.get_location_details", return_value=_sample_location()), \
         patch("apps.google_integrations.services.gbp_sync_service.fetch_multi_daily_metrics", return_value=metric_rows), \
         patch("apps.google_integrations.services.gbp_sync_service.list_monthly_search_keywords", return_value=[{"keyword": "heart hospital", "impressions_value": 50, "impressions_threshold": None}]):
        log = sync_business_gbp(business_a)

    assert log.status == GoogleSyncLog.STATUS_SUCCESS
    summary = get_gbp_dashboard_summary(business_a)
    assert summary["total_impressions"] == 120
    assert summary["website_clicks"] == 0   # explicit zero preserved!
    assert summary["call_clicks"] is None   # missing preserved as None!
    assert summary["direction_requests"] is None
    assert len(summary["keywords"]) == 1

    # Zero AI Answer Credits consumed
    assert list(CreditBalance.objects.filter(customer=customer_a).values_list("available_credits", flat=True)) == credits_before
    assert CreditTransaction.objects.filter(customer=customer_a).count() == tx_before

    # Partial sync when search keywords endpoint fails
    with patch("apps.google_integrations.services.gbp_sync_service.get_location_details", return_value=_sample_location()), \
         patch("apps.google_integrations.services.gbp_sync_service.fetch_multi_daily_metrics", return_value=metric_rows), \
         patch("apps.google_integrations.services.gbp_sync_service.list_monthly_search_keywords", side_effect=GoogleServiceUnavailableError("503", status_code=503)):
        p_log = sync_business_gbp(business_a)
    assert p_log.status == GoogleSyncLog.STATUS_PARTIAL


@pytest.mark.django_db
def test_gbp_tenant_isolation_and_disconnect(client, customer_a, customer_b, business_a):
    _make_gbp_config(approved=True, enabled=True)
    conn = _make_gbp_conn(customer_a)
    mapping = BusinessProfileLocationMapping.objects.create(
        business=business_a, connection=conn, account_name="accounts/1", location_name="locations/1"
    )
    BusinessProfileDailyMetric.objects.create(
        business=business_a, mapping=mapping, metric_date=date(2026, 12, 1), metric_type="WEBSITE_CLICKS", value=7
    )

    client.force_login(customer_b)
    assert client.get(reverse("google_integrations:gbp_dashboard", args=[business_a.id])).status_code == 404
    assert client.post(reverse("google_integrations:gbp_disconnect", args=[business_a.id])).status_code == 404

    client.force_login(customer_a)
    dash = client.get(reverse("google_integrations:gbp_dashboard", args=[business_a.id]))
    assert dash.status_code == 200
    assert "Read-Only" in dash.content.decode()

    with patch("apps.google_integrations.services.oauth_service.revoke_token", return_value=True):
        disc = client.post(
            reverse("google_integrations:gbp_disconnect", args=[business_a.id]),
            {"business_id": business_a.id, "delete_synced_data": "1"},
        )
    assert disc.status_code == 302
    assert BusinessProfileLocationMapping.objects.filter(business=business_a).count() == 0
    assert BusinessProfileDailyMetric.objects.filter(business=business_a).count() == 0
    assert GoogleIntegrationAuditLog.objects.filter(customer=customer_a, service_type="gbp", event_type="disconnected").exists()
