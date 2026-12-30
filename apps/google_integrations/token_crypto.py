"""Fernet encryption-at-rest utilities for Google OAuth tokens and client secrets.

Never stores plaintext secrets in the database or logs.
In production, GOOGLE_TOKEN_ENCRYPTION_KEY must be explicitly configured.
In development/test, derives a domain-separated key from Django's SECRET_KEY.
"""
from __future__ import annotations

import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

ENCRYPTED_PREFIX = "enc::"


def _derive_fernet_key(raw_material: str) -> bytes:
    """Return a valid 32-byte urlsafe base64 Fernet key from arbitrary secret material."""
    raw = raw_material.strip()
    try:
        decoded = base64.urlsafe_b64decode(raw.encode("utf-8"))
        if len(decoded) == 32:
            # Verify it is canonical urlsafe base64 accepted by Fernet
            Fernet(raw.encode("utf-8"))
            return raw.encode("utf-8")
    except Exception:
        pass
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _get_fernet() -> Fernet:
    env_key = (
        os.getenv("GOOGLE_TOKEN_ENCRYPTION_KEY", "")
        or getattr(settings, "GOOGLE_TOKEN_ENCRYPTION_KEY", "")
        or ""
    ).strip()
    if env_key:
        return Fernet(_derive_fernet_key(env_key))

    environment = getattr(settings, "ENVIRONMENT", "development")
    if environment == "production":
        raise ImproperlyConfigured(
            "GOOGLE_TOKEN_ENCRYPTION_KEY must be set in production to encrypt Google OAuth tokens at rest."
        )

    derived_source = f"geo-google-token-v1:{settings.SECRET_KEY}"
    return Fernet(_derive_fernet_key(derived_source))


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a secret string using Fernet. Returns empty string for empty input."""
    if not plaintext:
        return ""
    if plaintext.startswith(ENCRYPTED_PREFIX):
        return plaintext
    token = _get_fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")
    return f"{ENCRYPTED_PREFIX}{token}"


def decrypt_secret(ciphertext: str) -> str:
    """Decrypt a Fernet-encrypted string. Returns empty string for empty input."""
    if not ciphertext:
        return ""
    if not ciphertext.startswith(ENCRYPTED_PREFIX):
        return ciphertext
    payload = ciphertext[len(ENCRYPTED_PREFIX):].encode("ascii")
    try:
        return _get_fernet().decrypt(payload).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Unable to decrypt stored Google credential. Check GOOGLE_TOKEN_ENCRYPTION_KEY.") from exc


def mask_secret(value: str, visible_tail: int = 4) -> str:
    """Return a non-sensitive masked display string (never reveals the secret)."""
    if not value:
        return ""
    cleaned = value.strip()
    if len(cleaned) <= visible_tail:
        return "••••••••"
    return f"••••••••{cleaned[-visible_tail:]}"
