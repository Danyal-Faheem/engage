"""Cache-backed fixed-window rate limiting helpers for Django views and DRF endpoints."""

from __future__ import annotations

import hashlib
import time

from django.conf import settings
from django.core.cache import caches
from django.core.cache.backends.base import BaseCache
from django.http import HttpRequest

_PERIOD_SECONDS: dict[str, int] = {
    "s": 1,
    "sec": 1,
    "second": 1,
    "seconds": 1,
    "m": 60,
    "min": 60,
    "minute": 60,
    "minutes": 60,
    "h": 3600,
    "hr": 3600,
    "hour": 3600,
    "hours": 3600,
    "d": 86400,
    "day": 86400,
    "days": 86400,
}


def parse_rate(rate: str) -> tuple[int, int]:
    """Parse a rate specification string such as ``"30/min"`` or ``"5/hour"``.

    Args:
        rate: Rate limit string in ``"<count>/<unit>"`` format.

    Returns:
        Tuple of ``(limit, period_seconds)``.

    Raises:
        ValueError: If the rate string is malformed or has a non-positive limit.
    """
    raw_num, sep, raw_unit = rate.strip().partition("/")
    if not sep:
        raise ValueError(f"Invalid rate format: {rate!r}")
    limit = int(raw_num.strip())
    if limit <= 0:
        raise ValueError(f"Rate limit must be positive: {rate!r}")
    unit = raw_unit.strip().lower()
    period = _PERIOD_SECONDS.get(unit)
    if period is None:
        raise ValueError(f"Unsupported rate unit in {rate!r}")
    return limit, period


def check_rate_limit(scope: str, key: str, rate: str) -> tuple[bool, int]:
    """Consume one unit in a cache-backed fixed-window rate limit bucket.

    Args:
        scope: Logical endpoint or feature scope (e.g. ``"auth_login"``).
        key: Caller discriminator (such as client IP or hashed token).
        rate: Rate specification string (e.g. ``"30/min"``).

    Returns:
        Tuple ``(allowed, retry_after_seconds)``; ``retry_after_seconds`` is ``0`` when allowed.
    """
    limit, period = parse_rate(rate)
    now = int(time.time())
    bucket = now // period
    retry_after = max(1, (bucket + 1) * period - now)
    key_digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    cache_key = f"rl:{scope}:{key_digest}:{bucket}"

    cache_backend = caches["default"]
    existing = cache_backend.get(cache_key)
    if isinstance(existing, int) and existing >= limit:
        return False, retry_after

    timeout = retry_after + 5
    if type(cache_backend).incr is not BaseCache.incr:
        cache_backend.add(cache_key, 0, timeout=timeout)
        try:
            count = int(cache_backend.incr(cache_key))
        except ValueError:
            cache_backend.set(cache_key, 1, timeout=timeout)
            count = 1
    else:
        count = (int(existing) if isinstance(existing, int) else 0) + 1
        cache_backend.set(cache_key, count, timeout=timeout)
    if count > limit:
        return False, retry_after
    return True, 0


def resolve_client_ip(request: HttpRequest) -> str:
    """Resolve the caller IP, trusting the rightmost ``X-Forwarded-For`` entry behind a proxy.

    Args:
        request: Incoming Django HTTP request.

    Returns:
        Client IP address string, or ``""`` when unavailable.
    """
    if getattr(settings, "SECURE_PROXY_SSL_HEADER", None) is not None:
        forwarded = str(request.META.get("HTTP_X_FORWARDED_FOR", ""))
        parts = [part.strip() for part in forwarded.split(",") if part.strip()]
        if parts:
            return parts[-1]
    return str(request.META.get("REMOTE_ADDR", "") or "").strip()
