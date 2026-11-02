"""HTTP client for LMS connector adapters with allowlist, retries, and token caching."""

from __future__ import annotations

import email.utils
import logging
import re
import time
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import requests
from django.core.cache import cache
from requests.auth import HTTPBasicAuth

from engage.connectors.models import Connector

logger = logging.getLogger(__name__)

DEFAULT_CONNECT_TIMEOUT = 3.0
DEFAULT_READ_TIMEOUT = 20.0
DEFAULT_MAX_BYTES = 5 * 1024 * 1024  # 5 MB
DEFAULT_MAX_PAGES = 2000
DEFAULT_MAX_ATTEMPTS = 4
DEFAULT_BACKOFF_FACTOR = 0.5
MAX_RETRY_AFTER_SECONDS = 60.0  # an upstream Retry-After must not park a worker for hours


def _origin_of(url: str) -> tuple[str, str, int | None]:
    """Return the (scheme, host, port) origin of an absolute URL, with default ports filled in.

    Args:
        url: Absolute http or https URL.

    Returns:
        Lower-cased scheme and host, and the explicit or default port.

    Raises:
        ValueError: If the URL has an invalid port.
    """
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port or {"http": 80, "https": 443}.get(scheme)
    return scheme, (parts.hostname or "").lower(), port


def _log_target(url: str) -> str:
    """Return a URL without its query string, so usernames in query parameters stay out of logs.

    Args:
        url: Full request URL.

    Returns:
        The URL with query and fragment removed.
    """
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


class ConnectorHttpError(Exception):
    """Exception raised for HTTP client and upstream communication failures."""

    VALID_ERROR_CODES: frozenset[str] = frozenset(
        {
            "auth_failed",
            "forbidden",
            "not_found",
            "rate_limited",
            "upstream_error",
            "invalid_payload",
            "too_large",
        }
    )

    def __init__(
        self,
        error_code: str,
        status_code: int | None = None,
        message: str = "",
    ) -> None:
        """Initialize ConnectorHttpError.

        Args:
            error_code: Stable error category code.
            status_code: Optional upstream HTTP status code.
            message: Safe error message (secrets must be omitted).
        """
        super().__init__(message or error_code)
        self.error_code = error_code
        self.status_code = status_code
        self.message = message

    def __str__(self) -> str:
        """Format human-readable error representation."""
        if self.status_code is not None:
            if self.message:
                return f"[{self.error_code}:{self.status_code}] {self.message}"
            return f"[{self.error_code}:{self.status_code}]"
        if self.message:
            return f"[{self.error_code}] {self.message}"
        return f"[{self.error_code}]"


def _sanitize_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    """Sanitize sensitive headers for logging."""
    if not headers:
        return {}
    sanitized: dict[str, str] = {}
    for k, v in headers.items():
        if k.lower() in ("authorization", "proxy-authorization", "cookie", "set-cookie"):
            sanitized[k] = "[REDACTED]"
        else:
            sanitized[k] = v
    return sanitized


class ConnectorHttpClient:
    """HTTP client wrapper enforcing timeouts, response caps, allowlists, and retries."""

    def __init__(
        self,
        connector: Connector,
        allowlist: Sequence[tuple[str, re.Pattern[str]]],
        *,
        token_fetcher: Callable[[], tuple[str, int]] | None = None,
        timeout: tuple[float, float] = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT),
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_pages: int = DEFAULT_MAX_PAGES,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        backoff_factor: float = DEFAULT_BACKOFF_FACTOR,
        session: requests.Session | None = None,
    ) -> None:
        """Initialize ConnectorHttpClient.

        Args:
            connector: Target Connector instance.
            allowlist: Sequence of (HTTP method, path regex pattern) pairs.
            token_fetcher: Optional callable returning (bearer_token, expires_in_seconds).
            timeout: Tuple of (connect_timeout, read_timeout) in seconds.
            max_bytes: Maximum response body size in bytes (default 5 MB).
            max_pages: Guard limit for pagination loops.
            max_attempts: Maximum retry attempts for transient errors.
            backoff_factor: Base factor for exponential backoff calculations.
            session: Optional pre-configured requests.Session.
        """
        self.connector = connector
        self.allowlist = tuple(allowlist)
        self.token_fetcher = token_fetcher
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.max_pages = max_pages
        self.max_attempts = max_attempts
        self.backoff_factor = backoff_factor
        self.session = session or requests.Session()

    def __repr__(self) -> str:
        """Return safe debug representation without secrets."""
        return (
            f"<ConnectorHttpClient: {self.connector.name} "
            f"[{self.connector.kind}] ({self.connector.id})>"
        )

    def close(self) -> None:
        """Close the underlying requests session."""
        self.session.close()

    def __enter__(self) -> ConnectorHttpClient:
        """Enter context manager."""
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """Exit context manager."""
        self.close()

    def _is_allowed(self, method: str, path: str) -> bool:
        """Check if method and path fully match a rule in the allowlist.

        Only the path is matched. Query strings never widen what a rule allows.

        Args:
            method: HTTP method.
            path: URL path without query string.

        Returns:
            True if permitted by allowlist, False otherwise.
        """
        method_upper = method.upper()
        for allowed_method, pattern in self.allowlist:
            if allowed_method.upper() == method_upper and pattern.fullmatch(path):
                return True
        return False

    def _verify_allowlist(self, method: str, path_or_url: str) -> None:
        """Verify request method and path against allowlist.

        Args:
            method: HTTP method.
            path_or_url: Path or fully qualified URL.

        Raises:
            ConnectorHttpError: If path or method is not allowed.
        """
        parsed = urllib.parse.urlsplit(path_or_url)
        path = parsed.path
        if not self._is_allowed(method, path):
            logger.warning(
                "Connector allowlist rejected request: %s %s",
                method.upper(),
                path,
            )
            raise ConnectorHttpError(
                "forbidden",
                message="Path not in connector allowlist",
            )

    def _resolve_url(self, path_or_url: str) -> str:
        """Resolve full target URL using internal or public base URL.

        Absolute URLs (for example pagination `next` links) are accepted only when their origin
        is the connector's public or internal origin. Anything else would receive the bearer
        token, so it is refused before a token is attached.

        Args:
            path_or_url: Path or full URL.

        Returns:
            Fully-qualified target URL.

        Raises:
            ConnectorHttpError: If an absolute URL points outside the connector origin.
        """
        target_base = (self.connector.internal_base_url or self.connector.base_url).rstrip("/")
        if path_or_url.startswith(("http://", "https://")):
            try:
                origin = _origin_of(path_or_url)
                allowed = {
                    _origin_of(self.connector.base_url),
                    _origin_of(self.connector.internal_base_url or self.connector.base_url),
                }
            except ValueError as err:
                raise ConnectorHttpError("forbidden", message="Invalid absolute URL") from err
            if origin not in allowed:
                raise ConnectorHttpError(
                    "forbidden",
                    message="Absolute URL is outside the connector origin",
                )
            parts = urllib.parse.urlsplit(path_or_url)
            subpath = parts.path + (f"?{parts.query}" if parts.query else "")
            return f"{target_base}{subpath}"
        if not path_or_url.startswith("/"):
            path_or_url = "/" + path_or_url
        return f"{target_base}{path_or_url}"

    def get_bearer_token(
        self,
        fetch_token_func: Callable[[], tuple[str, int]],
    ) -> str:
        """Retrieve cached bearer token or fetch and cache a new one.

        Args:
            fetch_token_func: Callable returning (access_token, expires_in_seconds).

        Returns:
            Valid bearer access token.
        """
        cache_key = f"connector:{self.connector.id}:token"
        cached = cache.get(cache_key)
        if cached is not None and isinstance(cached, str):
            return cached

        token, expires_in = fetch_token_func()
        ttl = max(1, expires_in - 60)
        cache.set(cache_key, token, timeout=ttl)
        return token

    def invalidate_token_cache(self) -> None:
        """Invalidate cached bearer token for this connector."""
        cache_key = f"connector:{self.connector.id}:token"
        cache.delete(cache_key)

    def _parse_retry_after(self, retry_after: str | None) -> float | None:
        """Parse Retry-After header as seconds or HTTP-date.

        Args:
            retry_after: Value of Retry-After header.

        Returns:
            Delay in seconds, or None if unparseable.
        """
        if not retry_after:
            return None
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            pass
        try:
            target_dt = email.utils.parsedate_to_datetime(retry_after)
            now_dt = datetime.now(UTC)
            return max(0.0, (target_dt - now_dt).total_seconds())
        except Exception:
            return None

    def _calculate_backoff(self, attempt: int) -> float:
        """Calculate exponential backoff delay for retry attempt.

        Args:
            attempt: 1-based attempt index.

        Returns:
            Backoff delay in seconds.
        """
        delay = self.backoff_factor * (2 ** (attempt - 1))
        return min(delay, 60.0)

    def _read_response(self, response: requests.Response) -> bytes:
        """Read and buffer response content, enforcing max_bytes limit.

        Args:
            response: Response object to read.

        Returns:
            Response content bytes.

        Raises:
            ConnectorHttpError: If Content-Length or body exceeds max_bytes.
        """
        content_length = response.headers.get("Content-Length")
        if content_length is not None:
            try:
                length = int(content_length)
                if length > self.max_bytes:
                    raise ConnectorHttpError(
                        "too_large",
                        status_code=response.status_code,
                        message=(
                            f"Response size {length} bytes exceeds maximum limit "
                            f"of {self.max_bytes} bytes"
                        ),
                    )
            except ValueError:
                pass

        if response._content is not False and response._content is not None:
            if len(response._content) > self.max_bytes:
                raise ConnectorHttpError(
                    "too_large",
                    status_code=response.status_code,
                    message=f"Response size exceeded maximum limit of {self.max_bytes} bytes",
                )
            return response._content

        if response.raw is None:
            response._content = b""
            return b""

        body = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            if chunk:
                body.extend(chunk)
                if len(body) > self.max_bytes:
                    raise ConnectorHttpError(
                        "too_large",
                        status_code=response.status_code,
                        message=(f"Response size exceeded maximum limit of {self.max_bytes} bytes"),
                    )
        content_bytes = bytes(body)
        response._content = content_bytes
        return content_bytes

    def request(
        self,
        method: str,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        data: Any = None,
        json: Any = None,
        headers: dict[str, str] | None = None,
        auth: Any = None,
        use_bearer: bool | None = None,
        token_fetcher: Callable[[], tuple[str, int]] | None = None,
    ) -> requests.Response:
        """Send an HTTP request with allowlist checking, retries, and token management.

        Args:
            method: HTTP method (GET, POST, etc.).
            path_or_url: Request path or full URL.
            params: Optional query parameters.
            data: Optional request body data.
            json: Optional JSON payload.
            headers: Optional request headers.
            auth: Optional HTTP auth tuple/handler.
            use_bearer: Whether to inject Bearer token (defaults to True if token fetcher present).
            token_fetcher: Override callable returning (access_token, expires_in).

        Returns:
            Buffered requests.Response object.

        Raises:
            ConnectorHttpError: On allowlist violation, timeouts, HTTP errors,
                or oversized response.
        """
        # 1. Allowlist verification before any network I/O
        self._verify_allowlist(method, path_or_url)

        full_url = self._resolve_url(path_or_url)
        req_headers = dict(headers or {})
        effective_fetcher = token_fetcher or self.token_fetcher

        if use_bearer is None:
            use_bearer = effective_fetcher is not None

        if use_bearer:
            if not effective_fetcher:
                raise ValueError("Bearer authentication requested but no token_fetcher configured")
            token = self.get_bearer_token(effective_fetcher)
            req_headers["Authorization"] = f"Bearer {token}"

        attempt = 0
        refreshed_token = False

        while attempt < self.max_attempts:
            attempt += 1
            logger.debug(
                "Connector HTTP %s %s (attempt %d/%d, headers: %s)",
                method.upper(),
                _log_target(full_url),
                attempt,
                self.max_attempts,
                _sanitize_headers(req_headers),
            )

            try:
                resp = self.session.request(
                    method=method.upper(),
                    url=full_url,
                    params=params,
                    data=data,
                    json=json,
                    headers=dict(req_headers),
                    auth=auth,
                    timeout=self.timeout,
                    stream=True,
                    allow_redirects=False,
                )
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as err:
                logger.warning(
                    "Network error on %s %s: %s (attempt %d/%d)",
                    method.upper(),
                    _log_target(full_url),
                    type(err).__name__,
                    attempt,
                    self.max_attempts,
                )
                if attempt < self.max_attempts:
                    time.sleep(self._calculate_backoff(attempt))
                    continue
                raise ConnectorHttpError(
                    "upstream_error",
                    message="Upstream connection error",
                ) from err
            except requests.exceptions.RequestException as err:
                raise ConnectorHttpError(
                    "upstream_error",
                    message="Upstream request failed",
                ) from err

            # Check for 401 and token invalidation/retry
            if resp.status_code == 401 and use_bearer and effective_fetcher and not refreshed_token:
                logger.info(
                    "Received 401 from %s, clearing token cache and retrying",
                    _log_target(full_url),
                )
                refreshed_token = True
                self.invalidate_token_cache()
                new_token = self.get_bearer_token(effective_fetcher)
                req_headers["Authorization"] = f"Bearer {new_token}"
                continue

            # Check retryable status codes: 429, 502, 503, 504
            if resp.status_code in (429, 502, 503, 504):
                if attempt < self.max_attempts:
                    backoff = self._parse_retry_after(resp.headers.get("Retry-After"))
                    if backoff is None:
                        backoff = self._calculate_backoff(attempt)
                    backoff = min(backoff, MAX_RETRY_AFTER_SECONDS)
                    logger.warning(
                        "Retryable status %d from %s; backing off for %.2fs (attempt %d/%d)",
                        resp.status_code,
                        _log_target(full_url),
                        backoff,
                        attempt,
                        self.max_attempts,
                    )
                    time.sleep(backoff)
                    continue

                if resp.status_code == 429:
                    raise ConnectorHttpError(
                        "rate_limited",
                        status_code=429,
                        message="Upstream rate limit exceeded",
                    )
                raise ConnectorHttpError(
                    "upstream_error",
                    status_code=resp.status_code,
                    message=f"Upstream server error HTTP {resp.status_code}",
                )

            if 300 <= resp.status_code < 400:
                raise ConnectorHttpError(
                    "upstream_error",
                    status_code=resp.status_code,
                    message="Upstream redirect refused; redirects are not followed",
                )

            # Check status codes
            if resp.status_code == 401:
                raise ConnectorHttpError(
                    "auth_failed",
                    status_code=401,
                    message="Upstream authentication failed",
                )
            if resp.status_code == 403:
                raise ConnectorHttpError(
                    "forbidden",
                    status_code=403,
                    message="Upstream access forbidden",
                )
            if resp.status_code == 404:
                raise ConnectorHttpError(
                    "not_found",
                    status_code=404,
                    message="Upstream resource not found",
                )
            if resp.status_code >= 400:
                raise ConnectorHttpError(
                    "upstream_error",
                    status_code=resp.status_code,
                    message=f"Upstream returned HTTP {resp.status_code}",
                )

            # Read and buffer response content under max_bytes limit
            self._read_response(resp)
            return resp

        raise ConnectorHttpError(
            "upstream_error",
            message="Exhausted maximum retry attempts",
        )

    def get(
        self,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        use_bearer: bool | None = None,
        token_fetcher: Callable[[], tuple[str, int]] | None = None,
    ) -> requests.Response:
        """Send a GET request."""
        return self.request(
            "GET",
            path_or_url,
            params=params,
            headers=headers,
            use_bearer=use_bearer,
            token_fetcher=token_fetcher,
        )

    def post(
        self,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        data: Any = None,
        json: Any = None,
        headers: dict[str, str] | None = None,
        auth: Any = None,
        use_bearer: bool | None = None,
        token_fetcher: Callable[[], tuple[str, int]] | None = None,
    ) -> requests.Response:
        """Send a POST request."""
        return self.request(
            "POST",
            path_or_url,
            params=params,
            data=data,
            json=json,
            headers=headers,
            auth=auth,
            use_bearer=use_bearer,
            token_fetcher=token_fetcher,
        )


__all__ = [
    "ConnectorHttpClient",
    "ConnectorHttpError",
    "HTTPBasicAuth",
]
