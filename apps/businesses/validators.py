"""Strict URL and domain validation helpers (no unrestricted website crawling)."""
from __future__ import annotations

import ipaddress
from urllib.parse import urlparse
from django.core.exceptions import ValidationError


def validate_public_http_url(value: str) -> None:
    """Ensure URLs use http/https and target a public domain rather than internal loopback/private IPs."""
    if not value:
        return
    parsed = urlparse(value.strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValidationError("Website URL must start with http:// or https://.")
    host = (parsed.hostname or "").strip().lower()
    if not host or "." not in host:
        raise ValidationError("Please enter a valid domain name (e.g., https://www.example.com).")
    if host in {"localhost", "127.0.0.1", "0.0.0.0"} or host.endswith(".local"):
        raise ValidationError("Local or internal hostnames are not permitted.")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_reserved or ip.is_link_local:
            raise ValidationError("Private or reserved IP addresses are not permitted.")
    except ValueError:
        pass
