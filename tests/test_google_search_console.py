"""Comprehensive mock-based regression & security tests for Google Search Console integration."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.businesses.models import Business
from apps.google_integrations.models import (
    GoogleIntegrationAuditLog,
    GoogleIntegrationConfig,
    GoogleOAuthConnection,
    GoogleOAuthState,
    GoogleSyncLog,
    SearchConsoleDailyMetric,
    SearchConsoleDimensionRow,
    SearchConsolePropertyMapping,
)
from apps.google_integrations.services.gsc_sync_service import (
    connect_business_gsc_property,
    sync_business_gsc,
)
from apps.google_integrations.services.oauth_service import get_valid_access_token
from apps.google_integrations.token_crypto import decrypt_secret
from apps.subscriptions.models import CreditBalance, CreditTransaction
from integrations.google_oauth import GSC_SCOPE, GoogleOAuthRevokedError
from integrations.google_search_console import (
    query_search_analytics,
    validate_property_against_business,
)


def _enable_gsc_config():
    cfg, _ = GoogleIntegrationConfig.objects.get_or_create(pk=1)
    cfg.gsc_enabled = True
    cfg.oauth_client_id = "test-client-id.apps.googleusercontent.com"
    cfg.set_client_secret("GOCSPX-test-secret-value-12345")
    cfg.save()
    return cfg


def _make_gsc_conn(customer, *, expired=False):
    conn = GoogleOAuthConnection(
        customer=customer,
        service_type=GoogleOAuthConnection.SERVICE_GSC,
        account_label="test@example.com",
        granted_scopes=[GSC_SCOPE],
        status=GoogleOAuthConnection.STATUS_CONNECTED,
    )
    conn.set_tokens(
        access_token="ya29.mock-access-token-secret",
        refresh_token="1//mock-refresh-token-secret",
        expires_in=-60 if expired else 3600,
    )
    conn.save()
    return conn


def _mock_http_response(status_code: int, json_body: dict):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_body
    resp.text = str(json_body)
    return resp


@pytest.mark.django_db
def test_gsc_oauth_start_callback_encryption_and_least_privilege_scope(client, customer_a, business_a):
    _enable_gsc_config()
    client.force_login(customer_a)

    # 1. Start OAuth flow
    resp = client.post(
        reverse("google_integrations:oauth_start", args=["gsc", business_a.id]),
        {"business_id": business_a.id},
    )
    assert resp.status_code == 302
    parsed = urlparse(resp["Location"])
    assert parsed.netloc == "accounts.google.com"
    qs = parse_qs(parsed.query)
    assert qs["scope"] == [GSC_SCOPE]
    assert qs["access_type"] == ["offline"]
    assert qs["include_granted_scopes"] == ["false"]
    state_token = qs["state"][0]

    # 2. Callback exchanges authorization code & stores ENCRYPTED tokens
    with patch("apps.google_integrations.services.oauth_service.exchange_code_for_tokens") as mock_ex:
        mock_ex.return_value = {
            "access_token": "ya29.real-secret-access-abc",
            "refresh_token": "1//real-secret-refresh-xyz",
            "expires_in": 3600,
            "scope": GSC_SCOPE,
        }
        cb_resp = client.get(
            reverse("google_integrations:oauth_callback", args=["gsc"]),
            {"state": state_token, "code": "mock-auth-code"},
        )
    assert cb_resp.status_code == 302
    assert reverse("google_integrations:gsc_select_property", args=[business_a.id]) in cb_resp["Location"]

    conn = GoogleOAuthConnection.objects.get(customer=customer_a, service_type="gsc")
    assert conn.encrypted_access_token.startswith("enc::")
    assert "ya29.real-secret-access-abc" not in conn.encrypted_access_token
    assert conn.encrypted_refresh_token.startswith("enc::")
    assert "1//real-secret-refresh-xyz" not in conn.encrypted_refresh_token
    assert decrypt_secret(conn.encrypted_access_token) == "ya29.real-secret-access-abc"
    assert decrypt_secret(conn.encrypted_refresh_token) == "1//real-secret-refresh-xyz"

    # 3. Tokens never exposed in connections page HTML
    page = client.get(reverse("google_integrations:connections", args=[business_a.id]))
    assert page.status_code == 200
    html = page.content.decode()
    assert "ya29.real-secret-access-abc" not in html
    assert "1//real-secret-refresh-xyz" not in html
    assert "GOCSPX-test-secret-value-12345" not in html

    # 4. State replay is rejected
    replay = client.get(
        reverse("google_integrations:oauth_callback", args=["gsc"]),
        {"state": state_token, "code": "mock-auth-code"},
    )
    assert replay.status_code == 302
    assert GoogleOAuthConnection.objects.filter(customer=customer_a).count() == 1
    assert GoogleIntegrationAuditLog.objects.filter(customer=customer_a, event_type="oauth_connected").exists()


@pytest.mark.django_db
def test_gsc_oauth_denied_and_cross_customer_state_rejected(client, customer_a, customer_b, business_a):
    _enable_gsc_config()
    state = GoogleOAuthState.objects.create(
        state_token="state-owned-by-a",
        customer=customer_a,
        business=business_a,
        service_type="gsc",
        expires_at=timezone.now() + timedelta(minutes=10),
    )

    # Customer B cannot consume Customer A's state
    client.force_login(customer_b)
    resp_b = client.get(
        reverse("google_integrations:oauth_callback", args=["gsc"]),
        {"state": state.state_token, "code": "x"},
    )
    assert resp_b.status_code == 302
    assert GoogleOAuthConnection.objects.count() == 0

    # Customer A denying authorization creates audit entry and no connection
    client.force_login(customer_a)
    resp_denied = client.get(
        reverse("google_integrations:oauth_callback", args=["gsc"]),
        {"state": state.state_token, "error": "access_denied"},
    )
    assert resp_denied.status_code == 302
    assert GoogleOAuthConnection.objects.count() == 0
    assert GoogleIntegrationAuditLog.objects.filter(customer=customer_a, event_type="oauth_denied").exists()


@pytest.mark.django_db
def test_gsc_token_refresh_and_revoked_access(customer_a):
    _enable_gsc_config()
    conn = _make_gsc_conn(customer_a, expired=True)

    with patch("apps.google_integrations.services.oauth_service.refresh_access_token") as mock_ref:
        mock_ref.return_value = {
            "access_token": "ya29.refreshed-token",
            "expires_in": 3600,
        }
        tok = get_valid_access_token(conn)
    assert tok == "ya29.refreshed-token"
    conn.refresh_from_db()
    assert conn.get_access_token() == "ya29.refreshed-token"
    assert GoogleIntegrationAuditLog.objects.filter(customer=customer_a, event_type="token_refreshed").exists()

    # Revoked refresh token marks connection as revoked
    conn.token_expires_at = timezone.now() - timedelta(seconds=60)
    conn.save()
    with patch(
        "apps.google_integrations.services.oauth_service.refresh_access_token",
        side_effect=GoogleOAuthRevokedError("invalid_grant"),
    ):
        with pytest.raises(GoogleOAuthRevokedError):
            get_valid_access_token(conn)
    conn.refresh_from_db()
    assert conn.status == GoogleOAuthConnection.STATUS_REVOKED
    assert GoogleIntegrationAuditLog.objects.filter(customer=customer_a, event_type="access_revoked").exists()


@pytest.mark.django_db
def test_gsc_property_validation_invalid_mismatch_and_multiple_businesses(customer_a, customer_b, business_a):
    _enable_gsc_config()
    conn_a = _make_gsc_conn(customer_a)
    biz_a2 = Business.objects.create(
        owner=customer_a,
        name="Deccan Dental Clinic",
        website_url="https://www.deccandental.in",
        category="Dental Clinic",
        country="India",
        city="Hyderabad",
        contact_email="dental@example.com",
    )

    assert validate_property_against_business("sc-domain:deccanheartcare.in", "deccanheartcare.in")[0] is True
    assert validate_property_against_business("https://blog.deccanheartcare.in/", "deccanheartcare.in")[1] == "subdomain_match"
    assert validate_property_against_business("https://otherdomain.com/", "deccanheartcare.in")[0] is False

    sites = [
        {"site_url": "sc-domain:deccanheartcare.in", "permission_level": "siteOwner"},
        {"site_url": "https://www.deccandental.in/", "permission_level": "siteFullUser"},
        {"site_url": "https://unverified.example.com/", "permission_level": "siteUnverifiedUser"},
        {"site_url": "https://wrongdomain.com/", "permission_level": "siteOwner"},
    ]
    with patch("apps.google_integrations.services.gsc_sync_service.list_sites", return_value=sites):
        # Unowned / arbitrary property rejected
        with pytest.raises(ValueError, match="not accessible"):
            connect_business_gsc_property(
                customer=customer_a, business=business_a, connection=conn_a, site_url="https://evil.com/"
            )
        # Unverified property rejected
        with pytest.raises(ValueError, match="unverified"):
            connect_business_gsc_property(
                customer=customer_a, business=business_a, connection=conn_a, site_url="https://unverified.example.com/"
            )
        # Mismatch rejected without explicit confirmation
        with pytest.raises(ValueError, match="does not match"):
            connect_business_gsc_property(
                customer=customer_a, business=business_a, connection=conn_a, site_url="https://wrongdomain.com/"
            )
        # Tenant B cannot map onto Tenant A's business or connection
        with pytest.raises(PermissionError):
            connect_business_gsc_property(
                customer=customer_b, business=business_a, connection=conn_a, site_url="sc-domain:deccanheartcare.in"
            )
        # Multiple properties for multiple businesses owned by Customer A succeed
        m1 = connect_business_gsc_property(
            customer=customer_a, business=business_a, connection=conn_a, site_url="sc-domain:deccanheartcare.in"
        )
        m2 = connect_business_gsc_property(
            customer=customer_a, business=biz_a2, connection=conn_a, site_url="https://www.deccandental.in/"
        )
    assert m1.site_url == "sc-domain:deccanheartcare.in"
    assert m2.site_url == "https://www.deccandental.in/"


@pytest.mark.django_db
def test_gsc_genai_rejects_query_dimension_and_strips_position():
    # Must reject 'query' dimension for scope='generativeAi'
    with pytest.raises(ValueError, match="query"):
        query_search_analytics(
            "tok",
            site_url="sc-domain:example.com",
            start_date=date(2026, 11, 1),
            end_date=date(2026, 11, 10),
            dimensions=["query"],
            scope="generativeAi",
        )

    # Even if provider returned a position field, client MUST force position=None for generativeAi
    with patch(
        "integrations.google_search_console.requests.post",
        return_value=_mock_http_response(
            200,
            {
                "rows": [
                    {"keys": ["https://example.com/cardiology"], "clicks": 12, "impressions": 200, "ctr": 0.06, "position": 3.5}
                ]
            },
        ),
    ) as mock_post:
        res = query_search_analytics(
            "tok",
            site_url="sc-domain:example.com",
            start_date=date(2026, 11, 1),
            end_date=date(2026, 11, 10),
            dimensions=["page"],
            search_type="web",
            scope="generativeAi",
        )
    assert mock_post.call_args.kwargs["json"]["scope"] == "generativeAi"
    assert res["rows"][0]["position"] is None
    assert res["rows"][0]["ctr"] == 6.0


@pytest.mark.django_db
def test_gsc_sync_incremental_zero_data_rate_limit_outage_and_zero_credits(customer_a, business_a):
    _enable_gsc_config()
    conn = _make_gsc_conn(customer_a)
    mapping = SearchConsolePropertyMapping.objects.create(
        business=business_a,
        connection=conn,
        site_url="sc-domain:deccanheartcare.in",
        permission_level="siteOwner",
    )

    credits_before = list(CreditBalance.objects.filter(customer=customer_a).values_list("available_credits", flat=True))
    tx_count_before = CreditTransaction.objects.filter(customer=customer_a).count()

    d_recent = (timezone.localdate() - timedelta(days=3)).isoformat()
    def _fake_query(tok, *, site_url, start_date, end_date, dimensions, search_type="web", scope=None, row_limit=100):
        if scope == "generativeAi":
            assert "query" not in dimensions
            if dimensions == ["date"]:
                return {"rows": [{"keys": [d_recent], "clicks": 5, "impressions": 100, "ctr": 5.0, "position": None}], "is_truncated": False}
            if dimensions == ["page"]:
                return {"rows": [{"keys": ["https://www.deccanheartcare.in/cardiology"], "clicks": 5, "impressions": 100, "ctr": 5.0, "position": None}], "is_truncated": False}
            return {"rows": [], "is_truncated": False}
        if dimensions == ["date"]:
            return {"rows": [{"keys": [d_recent], "clicks": 20, "impressions": 500, "ctr": 4.0, "position": 7.2}], "is_truncated": False}
        if dimensions == ["query"]:
            return {"rows": [{"keys": ["best cardiology hyderabad"], "clicks": 10, "impressions": 200, "ctr": 5.0, "position": 4.1}], "is_truncated": False}
        if dimensions == ["page"]:
            return {"rows": [{"keys": ["https://www.deccanheartcare.in/cardiology"], "clicks": 2, "impressions": 300, "ctr": 0.67, "position": 8.0}], "is_truncated": False}
        return {"rows": [], "is_truncated": False}

    with patch("apps.google_integrations.services.gsc_sync_service.query_search_analytics", side_effect=_fake_query) as mock_q:
        log = sync_business_gsc(business_a, days=14)
    assert log.status == GoogleSyncLog.STATUS_SUCCESS
    assert log.rows_synced > 0
    assert SearchConsoleDailyMetric.objects.filter(business=business_a, scope="overall").exists()
    genai_daily = SearchConsoleDailyMetric.objects.get(business=business_a, scope="generativeAi")
    assert genai_daily.avg_position is None
    assert SearchConsoleDimensionRow.objects.filter(business=business_a, scope="generativeAi", dimension_type="query").count() == 0

    # Zero AI Answer Credits consumed!
    credits_after = list(CreditBalance.objects.filter(customer=customer_a).values_list("available_credits", flat=True))
    assert credits_after == credits_before
    assert CreditTransaction.objects.filter(customer=customer_a).count() == tx_count_before

    # Incremental second sync does NOT re-request full 14-day window for daily metric
    pre_dt = timezone.localdate() - timedelta(days=10)
    SearchConsoleDailyMetric.objects.create(
        business=business_a, mapping=mapping, metric_date=pre_dt, scope="overall", search_type="web", clicks=1, impressions=10, ctr=10.0, avg_position=5.0
    )
    # Fill dates from full_start to end-3 so incremental window kicks in
    full_end = timezone.localdate() - timedelta(days=2)
    full_start = full_end - timedelta(days=13)
    cur = full_start
    while cur < full_end - timedelta(days=2):
        SearchConsoleDailyMetric.objects.get_or_create(
            business=business_a, mapping=mapping, metric_date=cur, scope="overall", search_type="web",
            defaults={"clicks": 1, "impressions": 10, "ctr": 10.0, "avg_position": 5.0},
        )
        cur += timedelta(days=1)

    with patch("apps.google_integrations.services.gsc_sync_service.query_search_analytics", side_effect=_fake_query) as mock_q2:
        sync_business_gsc(business_a, days=14)
    first_daily_call = mock_q2.call_args_list[0].kwargs
    assert first_daily_call["start_date"] == full_end - timedelta(days=2)

    # Zero-data sync succeeds cleanly
    with patch("apps.google_integrations.services.gsc_sync_service.query_search_analytics", return_value={"rows": [], "is_truncated": False}):
        z_log = sync_business_gsc(business_a, days=7)
    assert z_log.status == GoogleSyncLog.STATUS_SUCCESS

    # HTTP 429 Rate Limit handled
    from integrations.google_oauth import GoogleRateLimitError, GoogleServiceUnavailableError
    with patch("apps.google_integrations.services.gsc_sync_service.query_search_analytics", side_effect=GoogleRateLimitError("quota exceeded", status_code=429)):
        rl_log = sync_business_gsc(business_a, days=7)
    assert rl_log.status == GoogleSyncLog.STATUS_RATE_LIMITED

    # Upstream outage handled
    with patch("apps.google_integrations.services.gsc_sync_service.query_search_analytics", side_effect=GoogleServiceUnavailableError("503 down", status_code=503)):
        out_log = sync_business_gsc(business_a, days=7)
    assert out_log.status == GoogleSyncLog.STATUS_FAILED

    # Partial sync when generativeAi throws 503
    def _partial_fn(tok, **kw):
        if kw.get("scope") == "generativeAi":
            raise GoogleServiceUnavailableError("GenAI temporarily unavailable", status_code=503)
        return {"rows": [], "is_truncated": False}

    with patch("apps.google_integrations.services.gsc_sync_service.query_search_analytics", side_effect=_partial_fn):
        p_log = sync_business_gsc(business_a, days=7)
    assert p_log.status == GoogleSyncLog.STATUS_PARTIAL


@pytest.mark.django_db
def test_gsc_tenant_isolation_and_disconnect_deletes_data(client, customer_a, customer_b, business_a):
    _enable_gsc_config()
    conn = _make_gsc_conn(customer_a)
    mapping = SearchConsolePropertyMapping.objects.create(
        business=business_a, connection=conn, site_url="sc-domain:deccanheartcare.in"
    )
    SearchConsoleDailyMetric.objects.create(
        business=business_a, mapping=mapping, metric_date=date(2026, 12, 1), scope="overall", clicks=15, impressions=200, ctr=7.5, avg_position=5.0
    )

    # Customer B cannot access Customer A's GSC dashboard or disconnect
    client.force_login(customer_b)
    assert client.get(reverse("google_integrations:gsc_dashboard", args=[business_a.id])).status_code == 404
    assert client.post(reverse("google_integrations:gsc_disconnect", args=[business_a.id])).status_code == 404

    # Customer A disconnects and deletes stored metric data
    client.force_login(customer_a)
    dash = client.get(reverse("google_integrations:gsc_dashboard", args=[business_a.id]))
    assert dash.status_code == 200
    assert "Google AI Overviews" in dash.content.decode()

    with patch("apps.google_integrations.services.oauth_service.revoke_token", return_value=True):
        disc = client.post(
            reverse("google_integrations:gsc_disconnect", args=[business_a.id]),
            {"business_id": business_a.id, "delete_synced_data": "1"},
        )
    assert disc.status_code == 302
    assert SearchConsolePropertyMapping.objects.filter(business=business_a).count() == 0
    assert SearchConsoleDailyMetric.objects.filter(business=business_a).count() == 0
    conn.refresh_from_db()
    assert conn.status == GoogleOAuthConnection.STATUS_DISCONNECTED
    assert conn.encrypted_refresh_token == ""
    assert GoogleIntegrationAuditLog.objects.filter(customer=customer_a, event_type="disconnected").exists()
