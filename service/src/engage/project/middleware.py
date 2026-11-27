"""Security and observability middleware for the Engage platform."""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

from engage.audit.context import reset_audit_context, set_audit_context
from engage.project.observability import observe_http_request
from engage.project.ratelimit import resolve_client_ip

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}\Z")


class RequestObservabilityMiddleware:
    """Attach correlation request IDs, audit context, and HTTP latency metrics per request."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        """Initialize middleware with response handler callable.

        Args:
            get_response: The next middleware or view handler in the chain.
        """
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Bind request correlation context, echo ``X-Request-ID``, and record request duration.

        Args:
            request: The incoming HTTP request.

        Returns:
            The HTTP response carrying an ``X-Request-ID`` header.
        """
        from django.conf import settings

        proxy_trusted = getattr(settings, "SECURE_PROXY_SSL_HEADER", None) is not None
        raw_req_id = request.META.get("HTTP_X_REQUEST_ID", "")
        if proxy_trusted and isinstance(raw_req_id, str) and _REQUEST_ID_RE.match(raw_req_id):
            request_id = raw_req_id
        else:
            request_id = uuid.uuid4().hex

        client_ip = resolve_client_ip(request)
        request.request_id = request_id  # type: ignore[attr-defined]
        token = set_audit_context(request_id, client_ip)
        start = time.perf_counter()
        status_code = 500
        try:
            response = self.get_response(request)
            status_code = response.status_code
            response["X-Request-ID"] = request_id
            return response
        finally:
            observe_http_request(
                request.method or "OTHER",
                status_code,
                max(0.0, time.perf_counter() - start),
            )
            reset_audit_context(token)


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
