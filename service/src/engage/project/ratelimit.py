"""Cache-backed fixed-window rate limiting helpers for Django views and DRF endpoints."""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import time
from typing import NamedTuple

from django.conf import settings
from django.core.cache import caches
from django.core.cache.backends.base import BaseCache
from django.http import HttpRequest

logger = logging.getLogger(__name__)

_IPV6_64_NETWORK_MASK = ((1 << 128) - 1) ^ ((1 << 64) - 1)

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


class _Bucket(NamedTuple):
    """One fixed-window rate limit bucket for a scope and client key."""

    limit: int
    cache_key: str
    timeout: int
    retry_after: int


def _bucket(scope: str, key: str, rate: str) -> _Bucket:
    """Compute the fixed-window bucket that applies right now.

    Args:
        scope: Logical endpoint or feature scope.
        key: Caller discriminator, hashed into the cache key.
        rate: Rate specification string (e.g. ``"30/min"``).

    Returns:
        The bucket with its limit, cache key, cache timeout and seconds until the window resets.

    Raises:
        ValueError: If the rate string is malformed (a configuration error, never swallowed).
    """
    limit, period = parse_rate(rate)
    now = int(time.time())
    window = now // period
    retry_after = max(1, (window + 1) * period - now)
    key_digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    return _Bucket(
        limit=limit,
        cache_key=f"rl:{scope}:{key_digest}:{window}",
        timeout=retry_after + 5,
        retry_after=retry_after,
    )


def _current_count(cache_backend: BaseCache, cache_key: str) -> int:
    """Read a bucket's count, treating a missing or non-integer value as zero.

    Args:
        cache_backend: Cache holding the bucket.
        cache_key: Bucket cache key.

    Returns:
        The number of units consumed in the current window.
    """
    existing = cache_backend.get(cache_key)
    return existing if isinstance(existing, int) else 0


def _increment(cache_backend: BaseCache, bucket: _Bucket) -> int:
    """Add one unit to a bucket and return the resulting count.

    Backends that override ``incr`` (Redis, locmem) increment atomically. Backends that do not
    (``DatabaseCache``, ``FileBasedCache``) use the get-then-set fallback below. Concurrent requests
    can read the same count and overwrite each other's increment there, so the limit is a soft limit
    and can be exceeded by roughly the number of concurrent requests. An atomic version would need a
    new table, which is deliberately not built.

    Args:
        cache_backend: Cache holding the bucket.
        bucket: Bucket to increment.

    Returns:
        The count after the increment.
    """
    if type(cache_backend).incr is not BaseCache.incr:
        cache_backend.add(bucket.cache_key, 0, timeout=bucket.timeout)
        try:
            return int(cache_backend.incr(bucket.cache_key))
        except ValueError:
            cache_backend.set(bucket.cache_key, 1, timeout=bucket.timeout)
            return 1
    # Soft limit: get-then-set (see the docstring above).
    count = _current_count(cache_backend, bucket.cache_key) + 1
    cache_backend.set(bucket.cache_key, count, timeout=bucket.timeout)
    return count


def _log_fail_open(scope: str, exc: Exception) -> None:
    """Log a rate limit cache failure without its message, which may contain backend details.

    Args:
        scope: Rate limit scope that was being checked.
        exc: The exception raised by the cache.
    """
    logger.warning(
        "Rate limit cache error for scope=%s; failing open (%s)", scope, type(exc).__name__
    )


def check_rate_limit(scope: str, key: str, rate: str) -> tuple[bool, int]:
    """Consume one unit in a fixed-window bucket and refuse once the limit is exceeded.

    Fails open: if the cache raises, the request is allowed and a warning is logged.

    Args:
        scope: Logical endpoint or feature scope (e.g. ``"auth_login"``).
        key: Caller discriminator (such as client IP or hashed token).
        rate: Rate specification string (e.g. ``"30/min"``).

    Returns:
        Tuple ``(allowed, retry_after_seconds)``; ``retry_after_seconds`` is ``0`` when allowed.
    """
    bucket = _bucket(scope, key, rate)
    try:
        cache_backend = caches["default"]
        if _current_count(cache_backend, bucket.cache_key) >= bucket.limit:
            return False, bucket.retry_after
        count = _increment(cache_backend, bucket)
    except Exception as exc:
        _log_fail_open(scope, exc)
        return True, 0
    if count > bucket.limit:
        return False, bucket.retry_after
    return True, 0


def rate_limit_exhausted(scope: str, key: str, rate: str) -> tuple[bool, int]:
    """Report whether a bucket has used its whole budget, without consuming a unit.

    Pair with ``record_rate_limit_hit`` to count only specific outcomes, such as failed attempts.
    Fails open: if the cache raises, the bucket is reported as not exhausted.

    Args:
        scope: Logical endpoint or feature scope.
        key: Caller discriminator.
        rate: Rate specification string (e.g. ``"60/min"``).

    Returns:
        Tuple ``(exhausted, retry_after_seconds)``; ``retry_after_seconds`` is ``0`` when not
        exhausted.
    """
    bucket = _bucket(scope, key, rate)
    try:
        exhausted = _current_count(caches["default"], bucket.cache_key) >= bucket.limit
    except Exception as exc:
        _log_fail_open(scope, exc)
        return False, 0
    return (True, bucket.retry_after) if exhausted else (False, 0)


def record_rate_limit_hit(scope: str, key: str, rate: str) -> None:
    """Add one unit to a bucket without refusing anything. Fails open.

    Args:
        scope: Logical endpoint or feature scope.
        key: Caller discriminator.
        rate: Rate specification string (e.g. ``"60/min"``).
    """
    bucket = _bucket(scope, key, rate)
    try:
        _increment(caches["default"], bucket)
    except Exception as exc:
        _log_fail_open(scope, exc)


def resolve_client_ip(request: HttpRequest) -> str:
    """Resolve the caller IP from ``X-Forwarded-For`` behind trusted proxies.

    When proxies are trusted (``SECURE_PROXY_SSL_HEADER`` is set), the address is the Nth entry
    counted from the right, where N is ``ENGAGE_TRUSTED_PROXY_COUNT``. N equals the number of
    proxies that append to the header. If the header has fewer than N entries, it cannot identify
    the client, so the connection's ``REMOTE_ADDR`` is used.

    Args:
        request: Incoming Django HTTP request.

    Returns:
        Client IP address string, or ``""`` when unavailable.
    """
    if getattr(settings, "SECURE_PROXY_SSL_HEADER", None) is not None:
        forwarded = str(request.META.get("HTTP_X_FORWARDED_FOR", ""))
        parts = [part.strip() for part in forwarded.split(",") if part.strip()]
        hops = int(getattr(settings, "ENGAGE_TRUSTED_PROXY_COUNT", 1))
        if len(parts) >= hops:
            return parts[-hops]
    return str(request.META.get("REMOTE_ADDR", "") or "").strip()


def rate_limit_client_key(request: HttpRequest) -> str:
    """Return the rate-limit bucket identity for the request's client.

    IPv6 clients are grouped by their /64 prefix, because one subscriber usually controls a whole
    /64. IPv4 addresses are used unchanged. IPv4-mapped IPv6 addresses (``::ffff:a.b.c.d``) are
    treated as IPv4; grouping them by /64 would put every IPv4 client into one bucket.

    Args:
        request: Incoming Django HTTP request.

    Returns:
        The IPv4 address, the IPv6 /64 network in CIDR form, the raw value when it is not an IP
        address, or ``"unknown"`` when no address is available.
    """
    address = resolve_client_ip(request)
    if not address:
        return "unknown"
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        prefix = int(ip) & _IPV6_64_NETWORK_MASK
        return str(ipaddress.IPv6Network((prefix, 64)))
    return address
