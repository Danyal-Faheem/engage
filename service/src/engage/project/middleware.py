"""Security middleware for the Engage platform."""

from __future__ import annotations

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse


class ContentSecurityPolicyMiddleware:
    """Forbid framing by default; LTI views opt in with their own frame-ancestors policy."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        """Initialize middleware with response handler callable.

        Args:
            get_response: The next middleware or view handler in the chain.
        """
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Add a frame-ancestors 'none' directive unless the view already set one.

        Args:
            request: The incoming HTTP request.

        Returns:
            The HTTP response with a frame-ancestors directive in its CSP header.
        """
        response = self.get_response(request)
        existing_csp = response.get("Content-Security-Policy", "")
        if "frame-ancestors" not in existing_csp:
            directive = "frame-ancestors 'none'"
            response["Content-Security-Policy"] = (
                f"{existing_csp}; {directive}" if existing_csp else directive
            )
        return response
