"""DRF throttle classes that fail open when their cache is unavailable.

Each throttle reads and writes the Django cache on every request it covers. If that cache is
broken (for example the ``engage_cache`` table is missing), the default behaviour is an unhandled
exception and an HTTP 500 for every affected API call. These classes allow the request instead and
log a warning, so a cache outage disables throttling rather than the API.
"""

from __future__ import annotations

import logging
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from rest_framework.request import Request
from rest_framework.throttling import (
    AnonRateThrottle,
    BaseThrottle,
    ScopedRateThrottle,
    SimpleRateThrottle,
    UserRateThrottle,
)

from engage.integrations.models import ApiToken
from engage.project.ratelimit import rate_limit_client_key

logger = logging.getLogger(__name__)

# Configuration and programming errors propagate. Any other exception is treated as a cache or
# database outage and fails open, so an unlisted backend error cannot turn into a 500 on the API.
_PROPAGATED_ERRORS: tuple[type[Exception], ...] = (ImproperlyConfigured, TypeError, NameError)


class FailOpenThrottleMixin(BaseThrottle):
    """Mixin listed before a DRF throttle class; it turns cache errors into an allowed request.

    It also replaces DRF's client identity with ``rate_limit_client_key``, the key the login rate
    limits use, so an API client and a login client behind the same proxy are counted the same way.
    """

    def get_ident(self, request: Request) -> str:
        """Identify the client as the login rate limits do.

        DRF's default takes the leftmost ``X-Forwarded-For`` entry for short chains and keys IPv6
        clients by full address. This uses the trusted-proxy address and the IPv6 /64 grouping that
        ``ratelimit`` applies.

        Args:
            request: The DRF request being throttled.

        Returns:
            The client key used in the throttle's cache key.
        """
        return rate_limit_client_key(request._request)

    def allow_request(self, request: Request, view: Any) -> bool:
        """Delegate to the throttle, allowing the request if its cache raises.

        Args:
            request: The DRF request being throttled.
            view: The view handling the request.

        Returns:
            The throttle decision, or ``True`` when the cache raised. Only the exception class is
            logged, because its message may contain backend details.

        Raises:
            ImproperlyConfigured: When the view names a scope with no rate, or a setting is invalid.
            TypeError: For a programming error in the throttle or its cache calls.
            NameError: For a programming error in the throttle or its cache calls.
        """
        try:
            return super().allow_request(request, view)
        except _PROPAGATED_ERRORS:
            raise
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


class ApiTokenThrottle(FailOpenThrottleMixin, SimpleRateThrottle):
    """Per-token throttle (``api_token`` rate) for requests made with a public API token.

    The budget belongs to the token, so one client's token cannot use up another client's.
    """

    scope = "api_token"

    def get_cache_key(self, request: Request, view: object) -> str | None:
        """Key the budget on the token row that authenticated the request.

        Args:
            request: The DRF request being throttled.
            view: The view handling the request.

        Returns:
            The cache key, or None when the request carries no API token.
        """
        token = request.auth
        if not isinstance(token, ApiToken):
            return None
        return self.cache_format % {"scope": self.scope, "ident": str(token.pk)}


class ContentReportThrottle(FailOpenScopedRateThrottle):
    """Budget for filing content reports, counted per signed-in account instead of per client IP.

    The view names its scope in ``content_report_scope``. The default scoped throttle reads
    ``throttle_scope``, so a view's other actions are not counted against this budget.
    """

    scope_attr = "content_report_scope"

    def get_ident(self, request: Request) -> str:
        """Key the budget on the account, so members behind one campus address do not share it.

        Args:
            request: The DRF request being throttled. The view requires a signed-in user.

        Returns:
            The account key used in the throttle's cache key.
        """
        return f"user:{request.user.pk}"
