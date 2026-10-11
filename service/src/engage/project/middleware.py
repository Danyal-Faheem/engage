"""Security middleware for the Engage platform."""

from __future__ import annotations

from collections.abc import Callable

from django.conf import settings
from django.http import HttpRequest, HttpResponse


class ContentSecurityPolicyMiddleware:
    """Set Content-Security-Policy header with configurable frame-ancestors."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        """Initialize middleware with response handler callable.

        Args:
            get_response: The next middleware or view handler in the chain.
        """
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Process the request and inject frame-ancestors into CSP headers.

        Args:
            request: The incoming HTTP request.

        Returns:
            The HTTP response with Content-Security-Policy headers applied.
        """
        response = self.get_response(request)
        configured_ancestors = getattr(settings, "LTI_FRAME_ANCESTORS", []) or getattr(
            settings, "CSP_FRAME_ANCESTORS", []
        )
        origins: list[str] = []
        if isinstance(configured_ancestors, str):
            origins.extend(configured_ancestors.split())
        elif isinstance(configured_ancestors, (list, tuple, set)):
            origins.extend(str(item) for item in configured_ancestors)

        try:
            from engage.lti.models import LTIRegistration

            active_issuers = LTIRegistration.objects.filter(enabled=True).values_list(
                "issuer", flat=True
            )
            origins.extend(active_issuers)
        except Exception:
            pass

        cleaned_origins: list[str] = []
        for origin in origins:
            item = origin.strip().rstrip("/")
            if item and item not in cleaned_origins:
                cleaned_origins.append(item)

        origins_str = " ".join(cleaned_origins)
        directive = (
            f"frame-ancestors 'self' {origins_str}".strip()
            if origins_str
            else "frame-ancestors 'self'"
        )
        existing_csp = response.get("Content-Security-Policy", "")
        if existing_csp:
            if "frame-ancestors" not in existing_csp:
                response["Content-Security-Policy"] = f"{existing_csp}; {directive}"
        else:
            response["Content-Security-Policy"] = directive
        return response
