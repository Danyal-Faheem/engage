"""DRF throttle classes that fail open when their cache is unavailable.

Each throttle reads and writes the Django cache on every request it covers. If that cache is
broken (for example the ``engage_cache`` table is missing), the default behaviour is an unhandled
exception and an HTTP 500 for every affected API call. These classes allow the request instead and
log a warning, so a cache outage disables throttling rather than the API.
"""

from __future__ import annotations

import logging
from typing import Any

from rest_framework.request import Request
from rest_framework.throttling import (
    AnonRateThrottle,
    BaseThrottle,
    ScopedRateThrottle,
    UserRateThrottle,
)

logger = logging.getLogger(__name__)


class FailOpenThrottleMixin(BaseThrottle):
    """Mixin listed before a DRF throttle class; it turns cache errors into an allowed request."""

    def allow_request(self, request: Request, view: Any) -> bool:
        """Delegate to the throttle, allowing the request if its cache raises.

        Args:
            request: The DRF request being throttled.
            view: The view handling the request.

        Returns:
            The throttle decision, or ``True`` when the cache raised. Only the exception class is
            logged, because its message may contain backend details.
        """
        try:
            return super().allow_request(request, view)
        except Exception as exc:
            logger.warning(
                "API throttle cache error for %s; failing open (%s)",
                type(self).__name__,
                type(exc).__name__,
            )
            return True


class FailOpenUserRateThrottle(FailOpenThrottleMixin, UserRateThrottle):
    """Per-user throttle (``ENGAGE_THROTTLE_USER``) that fails open."""


class FailOpenAnonRateThrottle(FailOpenThrottleMixin, AnonRateThrottle):
    """Per-client anonymous throttle (``ENGAGE_THROTTLE_ANON``) that fails open."""


class FailOpenScopedRateThrottle(FailOpenThrottleMixin, ScopedRateThrottle):
    """Scoped throttle (``view.throttle_scope``) that fails open."""
