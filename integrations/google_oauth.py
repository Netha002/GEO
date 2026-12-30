"""Google OAuth 2.0 client helpers and shared Google API exception hierarchy.

Strict security practices:
- Least-privilege scopes:
  - Search Console: `https://www.googleapis.com/auth/webmasters.readonly` (read-only).
  - Business Profile: `https://www.googleapis.com/auth/business.manage` (official required scope;
    all Business Profile API methods in this codebase are strictly read-only GET calls).
- Requests offline access (`access_type=offline`, `prompt=consent`) without incremental scope bloat.
- Never logs or exposes access tokens, refresh tokens, or client secrets.
"""
from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlencode

import requests

from config.logging_utils import redact_secrets

logger = logging.getLogger(__name__)

GSC_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
GBP_SCOPE = "https://www.googleapis.com/auth/business.manage"

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"


class GoogleAPIError(Exception):
    """Base error for Google API failures."""

    def __init__(self, message: str, *, status_code: int | None = None, error_code: str = "") -> None:
        super().__init__(redact_secrets(message))
        self.status_code = status_code
        self.error_code = error_code


class GoogleOAuthError(GoogleAPIError):
    """OAuth authorization or token exchange failure."""


class GoogleOAuthRevokedError(GoogleOAuthError):
    """Raised when access/refresh token is expired, invalid, or revoked (`invalid_grant` / 401)."""


class GooglePermissionError(GoogleAPIError):
    """Raised on HTTP 403 insufficient permissions or unapproved API access."""


class GoogleRateLimitError(GoogleAPIError):
    """Raised on HTTP 429 quota/rate-limit exceeded."""


class GoogleServiceUnavailableError(GoogleAPIError):
    """Raised on HTTP 5xx, network timeout, or upstream outage."""


def build_authorization_url(
    *,
    client_id: str,
    redirect_uri: str,
    scope: str,
    state: str,
) -> str:
    """Build Google OAuth 2.0 authorization URL."""
    if not client_id:
        raise GoogleOAuthError("Google OAuth Client ID is not configured.")
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": scope,
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "false",
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def _parse_google_error(resp: requests.Response) -> tuple[str, str]:
    try:
        payload = resp.json()
    except Exception:
        return (resp.text or f"HTTP {resp.status_code}")[:300], ""
    err = payload.get("error")
    if isinstance(err, dict):
        msg = err.get("message") or str(err)
        code = err.get("status") or str(err.get("code") or "")
        return redact_secrets(str(msg))[:400], str(code)
    if isinstance(err, str):
        desc = payload.get("error_description") or err
        return redact_secrets(str(desc))[:400], err
    return f"HTTP {resp.status_code}", ""


def raise_for_google_response(resp: requests.Response, context: str = "Google API") -> None:
    """Map Google HTTP responses to typed exceptions without leaking secrets."""
    if 200 <= resp.status_code < 300:
        return
    msg, code = _parse_google_error(resp)
    full = f"{context} failed ({resp.status_code}): {msg}"
    if resp.status_code == 401 or code in {"invalid_grant", "UNAUTHENTICATED"}:
        raise GoogleOAuthRevokedError(full, status_code=resp.status_code, error_code=code)
    if resp.status_code == 403:
        raise GooglePermissionError(full, status_code=403, error_code=code)
    if resp.status_code == 429:
        raise GoogleRateLimitError(full, status_code=429, error_code=code)
    if resp.status_code >= 500:
        raise GoogleServiceUnavailableError(full, status_code=resp.status_code, error_code=code)
    raise GoogleAPIError(full, status_code=resp.status_code, error_code=code)


def exchange_code_for_tokens(
    *,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    timeout: int = 20,
) -> dict[str, Any]:
    """Exchange an OAuth authorization code for access and refresh tokens."""
    if not client_id or not client_secret:
        raise GoogleOAuthError("Google OAuth client credentials are not configured.")
    try:
        resp = requests.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise GoogleServiceUnavailableError(f"Could not reach Google OAuth token endpoint: {exc}") from exc

    raise_for_google_response(resp, context="Google OAuth token exchange")
    data = resp.json()
    if not data.get("access_token"):
        raise GoogleOAuthError("Google OAuth response did not include an access token.")
    return {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or "",
        "expires_in": int(data.get("expires_in", 3600)),
        "scope": data.get("scope") or "",
        "token_type": data.get("token_type") or "Bearer",
    }


def refresh_access_token(
    *,
    client_id: str,
    client_secret: str,
    refresh_token: str,
    timeout: int = 20,
) -> dict[str, Any]:
    """Refresh an expired Google OAuth access token using a stored refresh token."""
    if not refresh_token:
        raise GoogleOAuthRevokedError("No refresh token is stored for this Google connection.")
    if not client_id or not client_secret:
        raise GoogleOAuthError("Google OAuth client credentials are not configured.")
    try:
        resp = requests.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise GoogleServiceUnavailableError(f"Could not reach Google OAuth refresh endpoint: {exc}") from exc

    if resp.status_code in (400, 401):
        msg, code = _parse_google_error(resp)
        if code == "invalid_grant" or resp.status_code == 401 or "revoked" in msg.lower() or "expired" in msg.lower():
            raise GoogleOAuthRevokedError(
                f"Google OAuth access has been revoked or expired: {msg}",
                status_code=resp.status_code,
                error_code=code,
            )
    raise_for_google_response(resp, context="Google OAuth token refresh")
    data = resp.json()
    if not data.get("access_token"):
        raise GoogleOAuthError("Google OAuth refresh response did not include an access token.")
    return {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or "",
        "expires_in": int(data.get("expires_in", 3600)),
        "scope": data.get("scope") or "",
    }


def revoke_token(token: str, timeout: int = 15) -> bool:
    """Best-effort revoke of a Google OAuth token on disconnect."""
    if not token:
        return False
    try:
        resp = requests.post(
            GOOGLE_REVOKE_URL,
            params={"token": token},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=timeout,
        )
        return resp.status_code == 200
    except requests.RequestException as exc:
        logger.warning("Best-effort Google token revoke failed: %s", redact_secrets(str(exc)))
        return False
