"""Lightweight cache-backed rate limiting (zero extra dependencies, Redis in prod / LocMem locally)."""
from __future__ import annotations

import hashlib
import time

from django.conf import settings
from django.core.cache import cache


def _cache_key(bucket: str, identifier: str) -> str:
    digest = hashlib.sha256(f"{bucket}:{identifier}".encode("utf-8")).hexdigest()[:24]
    return f"geo_rl:{bucket}:{digest}"


def client_ip(request) -> str:
    xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
    if xff:
        return xff.split(",")[0].strip()[:64] or "unknown"
    return (request.META.get("REMOTE_ADDR") or "unknown").strip()[:64]


def check_rate_limit(bucket: str, identifier: str, *, limit: int, window_seconds: int) -> tuple[bool, int]:
    """Increment the fixed-window counter and return `(allowed, retry_after_seconds)`.

    Uses Django's cache framework (Redis in production, LocMemCache locally/tests).
    """
    if not getattr(settings, "RATE_LIMIT_ENABLED", True):
        return True, 0
    if limit <= 0 or window_seconds <= 0:
        return True, 0

    now = int(time.time())
    window_slot = now // window_seconds
    retry_after = max(1, (window_slot + 1) * window_seconds - now)
    key = f"{_cache_key(bucket, identifier)}:{window_slot}"

    added = cache.add(key, 1, timeout=window_seconds + 5)
    if added:
        return True, 0
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window_seconds + 5)
        count = 1
    if count > limit:
        return False, retry_after
    return True, 0


def peek_rate_limit(bucket: str, identifier: str, *, limit: int, window_seconds: int) -> tuple[bool, int]:
    """Check whether a bucket is already exhausted without incrementing it."""
    if not getattr(settings, "RATE_LIMIT_ENABLED", True):
        return True, 0
    now = int(time.time())
    window_slot = now // window_seconds
    retry_after = max(1, (window_slot + 1) * window_seconds - now)
    key = f"{_cache_key(bucket, identifier)}:{window_slot}"
    count = int(cache.get(key) or 0)
    if count >= limit:
        return False, retry_after
    return True, 0


def reset_rate_limit(bucket: str, identifier: str, *, window_seconds: int) -> None:
    """Reset the active window counter (e.g. after a successful login)."""
    now = int(time.time())
    window_slot = now // window_seconds
    key = f"{_cache_key(bucket, identifier)}:{window_slot}"
    cache.delete(key)
