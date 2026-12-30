"""OAuth 2.0 state management, token refresh, revocation, and audit helpers."""
from __future__ import annotations

import logging
import secrets
from datetime import timedelta
from typing import Optional

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from apps.google_integrations.models import (
    BusinessProfileDailyMetric,
    BusinessProfileKeywordMetric,
    BusinessProfileLocationMapping,
    GoogleIntegrationAuditLog,
    GoogleIntegrationConfig,
    GoogleOAuthConnection,
    GoogleOAuthState,
    SearchConsoleDailyMetric,
    SearchConsoleDimensionRow,
    SearchConsolePropertyMapping,
)
from config.logging_utils import redact_secrets
from integrations.google_oauth import (
    GBP_SCOPE,
    GSC_SCOPE,
    GoogleAPIError,
    GoogleOAuthError,
    GoogleOAuthRevokedError,
    build_authorization_url,
    exchange_code_for_tokens,
    refresh_access_token,
    revoke_token,
)

logger = logging.getLogger(__name__)

SERVICE_SCOPES = {
    GoogleOAuthConnection.SERVICE_GSC: GSC_SCOPE,
    GoogleOAuthConnection.SERVICE_GBP: GBP_SCOPE,
}


def get_integration_config(*, for_update: bool = False) -> GoogleIntegrationConfig:
    """Read-only safe singleton getter (never writes to DB during GET requests)."""
    if for_update:
        obj, _ = GoogleIntegrationConfig.objects.select_for_update().get_or_create(pk=1)
        return obj
    obj = GoogleIntegrationConfig.objects.filter(pk=1).first()
    return obj if obj is not None else GoogleIntegrationConfig(pk=1)


def log_google_audit(
    *,
    service_type: str,
    event_type: str,
    status: str = "ok",
    customer=None,
    business=None,
    message: str = "",
    metadata: Optional[dict] = None,
    ip_address: Optional[str] = None,
) -> GoogleIntegrationAuditLog:
    """Record a sanitized audit event (never stores tokens, secrets, or customer metrics)."""
    safe_meta = {}
    if isinstance(metadata, dict):
        blocked_keys = {"access_token", "refresh_token", "client_secret", "token", "secret", "code"}
        for k, v in metadata.items():
            if str(k).lower() in blocked_keys:
                continue
            safe_meta[str(k)] = redact_secrets(v) if isinstance(v, str) else v
    return GoogleIntegrationAuditLog.objects.create(
        customer=customer,
        business=business,
        service_type=service_type,
        event_type=event_type,
        status=status,
        message=redact_secrets(message)[:1000],
        metadata=safe_meta,
        ip_address=ip_address,
    )


def get_callback_uri(request, service_type: str) -> str:
    """Build absolute OAuth 2.0 redirect URI for the given Google service.

    Uses `settings.GOOGLE_OAUTH_REDIRECT_BASE_URL` when configured so reverse proxies
    always emit an exact deterministic callback URI matching Google Cloud Console.
    """
    from django.conf import settings

    path = reverse("google_integrations:oauth_callback", args=[service_type])
    fixed_base = (getattr(settings, "GOOGLE_OAUTH_REDIRECT_BASE_URL", "") or "").strip().rstrip("/")
    if fixed_base:
        return f"{fixed_base}{path}"
    return request.build_absolute_uri(path)


def start_oauth_flow(
    request,
    *,
    customer,
    business,
    service_type: str,
    redirect_after: str = "",
    ip_address: Optional[str] = None,
) -> str:
    """Create a single-use CSRF OAuth state and return the Google authorization URL."""
    if service_type not in SERVICE_SCOPES:
        raise GoogleOAuthError(f"Unsupported Google service: {service_type}")
    cfg = get_integration_config()
    if service_type == GoogleOAuthConnection.SERVICE_GSC and not cfg.is_gsc_ready():
        issues = cfg.gsc_readiness_issues()
        raise GoogleOAuthError(issues[0] if issues else "Google Search Console is not currently available.")
    if service_type == GoogleOAuthConnection.SERVICE_GBP and not cfg.is_gbp_ready():
        issues = cfg.gbp_readiness_issues()
        raise GoogleOAuthError(issues[0] if issues else "Google Business Profile API access is pending approval.")

    state_token = secrets.token_urlsafe(36)
    GoogleOAuthState.objects.create(
        state_token=state_token,
        customer=customer,
        business=business,
        service_type=service_type,
        redirect_after=redirect_after[:500],
        expires_at=timezone.now() + timedelta(minutes=15),
    )
    redirect_uri = get_callback_uri(request, service_type)
    auth_url = build_authorization_url(
        client_id=cfg.get_effective_client_id(),
        redirect_uri=redirect_uri,
        scope=SERVICE_SCOPES[service_type],
        state=state_token,
    )
    log_google_audit(
        service_type=service_type,
        event_type="oauth_started",
        customer=customer,
        business=business,
        message=f"Customer started OAuth 2.0 authorization for {service_type.upper()}.",
        ip_address=ip_address,
    )
    return auth_url


def validate_and_consume_state(
    *,
    customer,
    state_token: str,
    expected_service_type: str,
) -> GoogleOAuthState:
    """Validate OAuth state token ownership, expiry, service match, and single-use consumption."""
    cleaned = (state_token or "").strip()
    if not cleaned:
        raise GoogleOAuthError("Missing OAuth state parameter.")
    with transaction.atomic():
        state_obj = (
            GoogleOAuthState.objects.select_for_update(of=("self",))
            .select_related("business")
            .filter(state_token=cleaned)
            .first()
        )
        if state_obj is None:
            raise GoogleOAuthError("Invalid OAuth state parameter. Please restart the connection.")
        if state_obj.customer_id != customer.id:
            raise GoogleOAuthError("OAuth state does not belong to the signed-in account.")
        if state_obj.service_type != expected_service_type:
            raise GoogleOAuthError("OAuth state service mismatch.")
        if state_obj.consumed_at is not None:
            raise GoogleOAuthError("OAuth state has already been used. Please restart the connection.")
        if state_obj.is_expired:
            raise GoogleOAuthError("OAuth authorization session expired. Please try again.")
        state_obj.consumed_at = timezone.now()
        state_obj.save(update_fields=["consumed_at"])
        return state_obj


def complete_oauth_callback(
    request,
    *,
    customer,
    service_type: str,
    ip_address: Optional[str] = None,
) -> tuple[GoogleOAuthConnection, GoogleOAuthState]:
    """Validate callback, exchange authorization code, and store encrypted tokens."""
    if service_type not in SERVICE_SCOPES:
        raise GoogleOAuthError(f"Unsupported Google service: {service_type}")

    state_param = (request.GET.get("state") or "").strip()
    state_obj = validate_and_consume_state(
        customer=customer,
        state_token=state_param,
        expected_service_type=service_type,
    )

    error_param = (request.GET.get("error") or "").strip()
    if error_param:
        log_google_audit(
            service_type=service_type,
            event_type="oauth_denied",
            status="warning",
            customer=customer,
            business=state_obj.business,
            message=f"Google authorization was declined or returned error: {error_param}",
            metadata={"error": error_param},
            ip_address=ip_address,
        )
        raise GoogleOAuthError("Google authorization was cancelled or denied.")

    code = (request.GET.get("code") or "").strip()
    if not code:
        raise GoogleOAuthError("Google did not return an authorization code.")

    cfg = get_integration_config()
    redirect_uri = get_callback_uri(request, service_type)
    token_data = exchange_code_for_tokens(
        client_id=cfg.get_effective_client_id(),
        client_secret=cfg.get_effective_client_secret(),
        code=code,
        redirect_uri=redirect_uri,
    )

    granted = [s for s in (token_data.get("scope") or "").split() if s]
    required_scope = SERVICE_SCOPES[service_type]
    if granted and required_scope not in granted:
        log_google_audit(
            service_type=service_type,
            event_type="oauth_insufficient_scope",
            status="error",
            customer=customer,
            business=state_obj.business,
            message="Required read/management scope was not granted by user.",
            ip_address=ip_address,
        )
        raise GoogleOAuthError("The required Google permission was not granted. Please approve it and try again.")

    conn = GoogleOAuthConnection(
        customer=customer,
        service_type=service_type,
        account_label=f"{customer.email} (Google OAuth)",
        granted_scopes=granted or [required_scope],
        status=GoogleOAuthConnection.STATUS_CONNECTED,
        last_error="",
        connected_at=timezone.now(),
    )
    conn.set_tokens(
        access_token=token_data["access_token"],
        refresh_token=token_data.get("refresh_token") or None,
        expires_in=token_data.get("expires_in", 3600),
    )
    conn.save()

    log_google_audit(
        service_type=service_type,
        event_type="oauth_connected",
        status="ok",
        customer=customer,
        business=state_obj.business,
        message=f"Connected Google OAuth account for {service_type.upper()}.",
        metadata={"connection_id": conn.id, "scopes_count": len(conn.granted_scopes)},
        ip_address=ip_address,
    )
    return conn, state_obj


def get_valid_access_token(
    connection: GoogleOAuthConnection,
    *,
    force_refresh: bool = False,
) -> str:
    """Return a valid decrypted access token, refreshing transparently when expired."""
    if connection.status in (GoogleOAuthConnection.STATUS_DISCONNECTED, GoogleOAuthConnection.STATUS_REVOKED):
        raise GoogleOAuthRevokedError(
            f"Google connection is {connection.get_status_display()}. Please reconnect your Google account."
        )

    if not force_refresh and not connection.is_token_expired():
        token = connection.get_access_token()
        if token:
            return token

    refresh_tok = connection.get_refresh_token()
    if not refresh_tok:
        connection.status = GoogleOAuthConnection.STATUS_EXPIRED
        connection.last_error = "Access token expired and no refresh token is available. Please reconnect."
        connection.save(update_fields=["status", "last_error", "updated_at"])
        raise GoogleOAuthRevokedError(connection.last_error)

    cfg = get_integration_config()
    try:
        refreshed = refresh_access_token(
            client_id=cfg.get_effective_client_id(),
            client_secret=cfg.get_effective_client_secret(),
            refresh_token=refresh_tok,
        )
    except GoogleOAuthRevokedError as exc:
        connection.status = GoogleOAuthConnection.STATUS_REVOKED
        connection.last_error = redact_secrets(str(exc))[:500]
        connection.save(update_fields=["status", "last_error", "updated_at"])
        log_google_audit(
            service_type=connection.service_type,
            event_type="access_revoked",
            status="warning",
            customer=connection.customer,
            message="Google OAuth refresh token was revoked or expired.",
            metadata={"connection_id": connection.id},
        )
        raise
    except GoogleAPIError as exc:
        connection.last_error = redact_secrets(str(exc))[:500]
        connection.save(update_fields=["last_error", "updated_at"])
        raise

    connection.set_tokens(
        access_token=refreshed["access_token"],
        refresh_token=refreshed.get("refresh_token") or None,
        expires_in=refreshed.get("expires_in", 3600),
    )
    connection.status = GoogleOAuthConnection.STATUS_CONNECTED
    connection.last_error = ""
    connection.save(
        update_fields=[
            "encrypted_access_token",
            "encrypted_refresh_token",
            "token_expires_at",
            "status",
            "last_error",
            "updated_at",
        ]
    )
    log_google_audit(
        service_type=connection.service_type,
        event_type="token_refreshed",
        status="ok",
        customer=connection.customer,
        message="Refreshed Google OAuth access token.",
        metadata={"connection_id": connection.id},
    )
    return refreshed["access_token"]


def disconnect_business_service(
    *,
    customer,
    business,
    service_type: str,
    delete_synced_data: bool = True,
    ip_address: Optional[str] = None,
) -> dict:
    """Disconnect a business's GSC or GBP mapping, optionally purge synced metrics & revoke unused token."""
    deleted_metrics = 0
    conn_revoked = False

    with transaction.atomic():
        if service_type == GoogleOAuthConnection.SERVICE_GSC:
            mapping = SearchConsolePropertyMapping.objects.select_related("connection").filter(business=business).first()
            if not mapping:
                return {"disconnected": False, "deleted_metrics": 0, "connection_revoked": False}
            if mapping.connection.customer_id != customer.id:
                raise PermissionError("Cannot disconnect a connection owned by another customer.")
            conn = mapping.connection
            if delete_synced_data:
                c1, _ = SearchConsoleDailyMetric.objects.filter(business=business, mapping=mapping).delete()
                c2, _ = SearchConsoleDimensionRow.objects.filter(business=business, mapping=mapping).delete()
                deleted_metrics = c1 + c2
            mapping.delete()
            other_active = SearchConsolePropertyMapping.objects.filter(connection=conn, is_active=True).exists()
        elif service_type == GoogleOAuthConnection.SERVICE_GBP:
            mapping = BusinessProfileLocationMapping.objects.select_related("connection").filter(business=business).first()
            if not mapping:
                return {"disconnected": False, "deleted_metrics": 0, "connection_revoked": False}
            if mapping.connection.customer_id != customer.id:
                raise PermissionError("Cannot disconnect a connection owned by another customer.")
            conn = mapping.connection
            if delete_synced_data:
                c1, _ = BusinessProfileDailyMetric.objects.filter(business=business, mapping=mapping).delete()
                c2, _ = BusinessProfileKeywordMetric.objects.filter(business=business, mapping=mapping).delete()
                deleted_metrics = c1 + c2
            mapping.delete()
            other_active = BusinessProfileLocationMapping.objects.filter(connection=conn, is_active=True).exists()
        else:
            raise ValueError(f"Unsupported Google service: {service_type}")

        if not other_active:
            tok = conn.get_refresh_token() or conn.get_access_token()
            if tok:
                revoke_token(tok)
            conn.clear_tokens()
            conn.status = GoogleOAuthConnection.STATUS_DISCONNECTED
            conn.disconnected_at = timezone.now()
            conn.last_error = ""
            conn.save(
                update_fields=[
                    "encrypted_access_token",
                    "encrypted_refresh_token",
                    "token_expires_at",
                    "status",
                    "disconnected_at",
                    "last_error",
                    "updated_at",
                ]
            )
            conn_revoked = True

    log_google_audit(
        service_type=service_type,
        event_type="disconnected",
        status="ok",
        customer=customer,
        business=business,
        message=(
            f"Disconnected {service_type.upper()} from {business.name}."
            + (f" Purged {deleted_metrics} synced metric row(s)." if delete_synced_data else "")
        ),
        metadata={"deleted_metrics": deleted_metrics, "connection_revoked": conn_revoked},
        ip_address=ip_address,
    )
    return {
        "disconnected": True,
        "deleted_metrics": deleted_metrics,
        "connection_revoked": conn_revoked,
    }
