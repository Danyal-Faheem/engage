"""HTTP client for LMS connector adapters with allowlist, retries, and token caching."""

from __future__ import annotations

import base64
import email.utils
import hashlib
import json as json_lib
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
from engage.http_guard import (
    DEFAULT_CONNECT_TIMEOUT,
    REASON_ENCODING,
    REASON_HEADER,
    REASON_HOST_REFUSED,
    REASON_REDIRECT,
    REASON_TOO_LARGE,
    REASON_TRANSPORT,
    REASON_UNRESOLVABLE,
    REASON_URL,
    STREAM_CHUNK_SIZE,
    TOTAL_DEADLINE_SECONDS,
    EgressPolicy,
    GuardError,
    ResponseTooLarge,
    check_declared_length,
    egress_policy_for,
    guarded_request,
    parse_target,
    read_capped_body,
)
from engage.http_guard import origin_of as _origin_of

logger = logging.getLogger(__name__)

DEFAULT_READ_TIMEOUT = 20.0
DEFAULT_MAX_BYTES = 5 * 1024 * 1024  # 5 MB
DEFAULT_MAX_PAGES = 2000
DEFAULT_MAX_ATTEMPTS = 4
DEFAULT_BACKOFF_FACTOR = 0.5
MAX_RETRY_AFTER_SECONDS = 60.0  # an upstream Retry-After must not park a worker for hours

# An LMS can accept an opaque DOT access token, a JWT, or both, depending on the endpoint. Each
# token type is requested, cached and refreshed on its own, and sent under its own scheme.
TOKEN_TYPE_BEARER = "bearer"
TOKEN_TYPE_JWT = "jwt"
TOKEN_SCHEME_PREFIX: dict[str, str] = {TOKEN_TYPE_BEARER: "Bearer", TOKEN_TYPE_JWT: "JWT"}

_NUMERIC_SEGMENT = re.compile(r"\d+")

# Refused before the guard runs. The guard itself reports plain http as REASON_URL, which does not
# tell an operator what is wrong.
_PLAIN_HTTP = "plain_http"
# A refused address although this connector may use private ones, so it is a link-local one.
_LINK_LOCAL = "link_local"
# The error code and the hint for an operator, by the reason a guarded request failed. Hints are
# stored on sync jobs, so they are fixed text with nothing from the request.
_GUARD_FAILURES: dict[str, tuple[str, str]] = {
    REASON_HOST_REFUSED: (
        "forbidden",
        "The LMS address is private. Set the internal URL on this connector. "
        "It can be the same as the base URL.",
    ),
    _LINK_LOCAL: (
        "forbidden",
        "The internal URL has a link-local address (169.254.x.x or fe80::), and Engage never "
        "connects to those. Use another address of the LMS.",
    ),
    _PLAIN_HTTP: (
        "forbidden",
        "The LMS URL uses plain HTTP. Use an https:// URL on this connector.",
    ),
    REASON_URL: (
        "forbidden",
        "The LMS URL is not usable. Check the base URL and the internal URL on this connector: "
        "no user name or password, and no dot at the end of the host name.",
    ),
    REASON_HEADER: (
        "auth_failed",
        "The connector's secret, or the token the LMS issued, contains a line break or another "
        "character that is not allowed. Set the secret again without it.",
    ),
    REASON_REDIRECT: (
        "upstream_error",
        "The LMS answered with a redirect, and redirects are not followed. "
        "Set the URL on this connector to the final address of the LMS.",
    ),
    REASON_ENCODING: (
        "invalid_payload",
        "The LMS sent a compressed response that was not asked for. "
        "Turn off forced compression in front of the LMS.",
    ),
    REASON_UNRESOLVABLE: (
        "upstream_error",
        "The LMS host name does not resolve from the Engage server. "
        "Check DNS and the URLs on this connector. Proxy settings are ignored.",
    ),
    REASON_TRANSPORT: (
        "upstream_error",
        "Engage got no complete answer from the LMS. Check that the Engage server can reach it "
        "directly, because proxy settings are ignored.",
    ),
}


# For an adapter whose connector has no client ID or secret it can use.
NO_SECRET_HINT = (
    "Engage has no client ID or secret it can use for this connector. 'Client secret env' must "
    "name a variable that is set and that is not one of Engage's own settings. engage_doctor names "
    "the cause."
)


def operator_hint(message: str) -> str:
    """Return the fixed advice that a failure message repeats, such as "The LMS address is private".

    The rest of a message can hold a word that the LMS sent, so a browser gets only this advice.

    Args:
        message: Message of a ConnectorHttpError, or a text that contains one.

    Returns:
        The advice, or an empty string when the message has none.
    """
    return next((hint for _code, hint in _GUARD_FAILURES.values() if hint in message), "")


def endpoint_template(method: str, path_or_url: str) -> str:
    """Return "METHOD /path" with the query string dropped and identifiers masked.

    Numeric segments (cohort and team ids) become {id}, and course keys (which contain ":" or
    URL-encoded "%") become {course_key}. Usernames only ever travel in query strings, so the
    result never carries user data.

    Args:
        method: HTTP method.
        path_or_url: Request path or absolute URL.

    Returns:
        Endpoint label that is safe to store and log.
    """
    path = urllib.parse.urlsplit(path_or_url).path
    segments: list[str] = []
    for segment in path.split("/"):
        if _NUMERIC_SEGMENT.fullmatch(segment):
            segments.append("{id}")
        elif any(char in segment for char in ":%+"):
            segments.append("{course_key}")
        else:
            segments.append(segment)
    return f"{method.upper()} {'/'.join(segments)}"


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
        *,
        endpoint: str = "",
        hint: str = "",
    ) -> None:
        """Initialize ConnectorHttpError.

        Args:
            error_code: Stable error category code.
            status_code: Optional upstream HTTP status code.
            message: Safe error message (secrets must be omitted).
            endpoint: Endpoint template from endpoint_template (no query string), if known.
            hint: Fixed text that tells an operator what to do. It is stored on the sync job, so
                it must never contain anything from the request or the response.
        """
        super().__init__(message or error_code)
        self.error_code = error_code
        self.status_code = status_code
        self.message = message
        self.endpoint = endpoint
        self.hint = hint

    def __str__(self) -> str:
        """Format human-readable error representation."""
        if self.status_code is not None:
            if self.message:
                return f"[{self.error_code}:{self.status_code}] {self.message}"
            return f"[{self.error_code}:{self.status_code}]"
        if self.message:
            return f"[{self.error_code}] {self.message}"
        return f"[{self.error_code}]"

    def detail(self) -> str:
        """Describe the failure for storage on a sync job, without messages or URLs.

        The text is built only from the fixed hint, the HTTP status, the endpoint template and
        the class name of the underlying transport exception. Exception text is never included,
        because requests embeds full URLs (and so usernames in query strings) in it.

        Returns:
            Short detail such as "HTTP 401 POST /courses/{course_key}/instructor/...".
        """
        parts: list[str] = []
        if self.hint:
            parts.append(self.hint)
        if self.status_code is not None:
            parts.append(f"HTTP {self.status_code}")
        if self.endpoint:
            parts.append(self.endpoint)
        cause = self.__cause__
        if isinstance(cause, GuardError) and cause.__cause__ is not None:
            cause = cause.__cause__  # the transport error, such as SSLError
        if cause is not None:
            parts.append(f"({type(cause).__name__})")
        return " ".join(parts)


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


def _authorization_header(token_type: str, token: str) -> str:
    """Build the Authorization header value for an access token of the given type.

    Args:
        token_type: "bearer" or "jwt".
        token: Access token of that type.

    Returns:
        Header value such as "Bearer <token>" or "JWT <token>".
    """
    return f"{TOKEN_SCHEME_PREFIX[token_type]} {token}"


def _extract_next_link(link_header: str) -> str | None:
    """Return the first ``rel=next`` URL in an RFC 8288 Link header.

    Args:
        link_header: One or more folded Link header values.

    Returns:
        The next URL, or None when the header has no next relation.
    """
    if not link_header:
        return None
    for link in requests.utils.parse_header_links(link_header):
        if not isinstance(link, dict):
            continue
        rel = next(
            (value for key, value in link.items() if isinstance(key, str) and key.lower() == "rel"),
            "",
        )
        if "next" in str(rel).lower().split():
            url = link.get("url")
            if isinstance(url, str) and url.strip():
                return url.strip()
    return None


def connector_egress_policy(connector: Connector, url: str) -> EgressPolicy:
    """Decide which addresses and schemes a connector may use for one URL.

    Only an Open edX connector may have an ``http://`` base URL, because ``Connector`` requires
    https for the other kinds.

    Args:
        connector: The connector that makes the request.
        url: The absolute URL that will be requested.

    Returns:
        The policy for this URL.
    """
    return egress_policy_for(
        url,
        internal_base_url=connector.internal_base_url,
        http_base_url=connector.base_url if connector.kind == Connector.Kind.OPENEDX else "",
    )


class ConnectorHttpClient:
    """HTTP client wrapper enforcing timeouts, response caps, allowlists, and retries.

    Every request goes through ``engage.http_guard.guarded_request``, unless a session was
    injected.
    """

    def __init__(
        self,
        connector: Connector,
        allowlist: Sequence[tuple[str, re.Pattern[str]]],
        *,
        token_fetcher: Callable[[str], tuple[str, int]] | None = None,
        token_type_for: Callable[[str], str] | None = None,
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
            token_fetcher: Optional callable taking a token type ("bearer" or "jwt") and returning
                (access_token, expires_in_seconds).
            token_type_for: Optional callable mapping a request path (no query string) to the
                token type that endpoint accepts. Defaults to "bearer" for every path.
            timeout: Tuple of (connect_timeout, read_timeout) in seconds.
            max_bytes: Maximum response body size in bytes (default 5 MB).
            max_pages: Guard limit for pagination loops.
            max_attempts: Maximum retry attempts for transient errors.
            backoff_factor: Base factor for exponential backoff calculations.
            session: Session that sends the requests without the guard. For tests only.
        """
        self.connector = connector
        self.allowlist = tuple(allowlist)
        self.token_fetcher = token_fetcher
        # A test of the credentials sets this to {}. It then gets new tokens and keeps them here,
        # so that it neither passes with an old token nor drops the one that a sync uses.
        self.own_tokens: dict[str, str] | None = None
        self.token_type_for: Callable[[str], str] = token_type_for or (
            lambda _path: TOKEN_TYPE_BEARER
        )
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.max_pages = max_pages
        self.max_attempts = max_attempts
        self.backoff_factor = backoff_factor
        self.session = session

    def __repr__(self) -> str:
        """Return safe debug representation without secrets."""
        return (
            f"<ConnectorHttpClient: {self.connector.name} "
            f"[{self.connector.kind}] ({self.connector.id})>"
        )

    def close(self) -> None:
        """Close the injected session, if any."""
        if self.session is not None:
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
        if path_or_url.startswith("//") or (not parsed.scheme and parsed.netloc):
            logger.warning(
                "Connector allowlist rejected scheme-relative request: %s",
                method.upper(),
            )
            raise ConnectorHttpError(
                "forbidden",
                message="Path not in connector allowlist",
                endpoint=endpoint_template(method, path_or_url),
            )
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
                endpoint=endpoint_template(method, path_or_url),
            )

    def _resolve_url(self, path_or_url: str, *, endpoint: str = "") -> str:
        """Resolve full target URL using internal or public base URL.

        Absolute URLs (for example pagination `next` links) are accepted only when their origin
        is the connector's public or internal origin. Anything else would receive the bearer
        token, so it is refused before a token is attached.

        Args:
            path_or_url: Path or full URL.
            endpoint: Endpoint template to attach to a refusal, if known.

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
                raise ConnectorHttpError(
                    "forbidden", message="Invalid absolute URL", endpoint=endpoint
                ) from err
            if origin not in allowed:
                raise ConnectorHttpError(
                    "forbidden",
                    message="Absolute URL is outside the connector origin",
                    endpoint=endpoint,
                )
            parts = urllib.parse.urlsplit(path_or_url)
            subpath = parts.path + (f"?{parts.query}" if parts.query else "")
            return f"{target_base}{subpath}"
        if not path_or_url.startswith("/"):
            path_or_url = "/" + path_or_url
        return f"{target_base}{path_or_url}"

    def _token_cache_key(self, token_type: str) -> str:
        """Return the cache key for one token type of this connector.

        Includes a digest of the connector's target URLs and client ID so config edits
        immediately isolate stale cached tokens.

        Args:
            token_type: "bearer" or "jwt".

        Returns:
            Cache key, unique per connector configuration and token type.
        """
        target_key = "\0".join(
            (
                self.connector.base_url or "",
                self.connector.internal_base_url or "",
                self.connector.client_id or "",
            )
        )
        target_digest = hashlib.sha256(target_key.encode("utf-8")).hexdigest()[:16]
        return f"connector:{self.connector.id}:{target_digest}:token:{token_type}"

    def get_access_token(
        self,
        token_type: str,
        fetch_token_func: Callable[[str], tuple[str, int]],
    ) -> str:
        """Retrieve the cached token of one type, or fetch and cache a new one.

        Tokens live only in the Django cache, until they expire. The default production cache is a
        database table, so a database dump can contain them.

        Args:
            token_type: "bearer" or "jwt".
            fetch_token_func: Callable taking the token type and returning
                (access_token, expires_in_seconds).

        Returns:
            Valid access token of the requested type.

        Raises:
            ValueError: If token_type is not a known token type.
        """
        if token_type not in TOKEN_SCHEME_PREFIX:
            raise ValueError(f"Unknown token type: {token_type!r}")
        if self.own_tokens is not None:
            if token_type not in self.own_tokens:
                self.own_tokens[token_type] = fetch_token_func(token_type)[0]
            return self.own_tokens[token_type]
        cache_key = self._token_cache_key(token_type)
        cached = cache.get(cache_key)
        if cached is not None and isinstance(cached, str):
            return cached

        token, expires_in = fetch_token_func(token_type)
        ttl = max(1, expires_in - 60)
        cache.set(cache_key, token, timeout=ttl)
        return token

    def invalidate_token_cache(self, token_type: str) -> None:
        """Invalidate the cached token of one type, leaving the other types untouched.

        Args:
            token_type: "bearer" or "jwt".
        """
        if self.own_tokens is not None:
            self.own_tokens.pop(token_type, None)
            return
        cache.delete(self._token_cache_key(token_type))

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

    def _read_response(self, response: requests.Response, endpoint: str = "") -> bytes:
        """Read and buffer response content, enforcing max_bytes limit.

        Args:
            response: Response object to read.
            endpoint: Endpoint template to attach to any error raised.

        Returns:
            Response content bytes.

        Raises:
            ConnectorHttpError: If Content-Length or body exceeds max_bytes.
        """
        try:
            check_declared_length(response.headers.get("Content-Length"), self.max_bytes)
        except ResponseTooLarge as err:
            raise ConnectorHttpError(
                "too_large",
                status_code=response.status_code,
                message=(
                    f"Response size {err.declared} bytes exceeds maximum limit "
                    f"of {self.max_bytes} bytes"
                ),
                endpoint=endpoint,
            ) from None

        if response._content is not False and response._content is not None:
            if len(response._content) > self.max_bytes:
                raise ConnectorHttpError(
                    "too_large",
                    status_code=response.status_code,
                    message=f"Response size exceeded maximum limit of {self.max_bytes} bytes",
                    endpoint=endpoint,
                )
            return response._content

        if response.raw is None:
            response._content = b""
            return b""

        try:
            content_bytes = read_capped_body(
                response.iter_content(chunk_size=STREAM_CHUNK_SIZE), self.max_bytes
            )
        except ResponseTooLarge:
            raise ConnectorHttpError(
                "too_large",
                status_code=response.status_code,
                message=f"Response size exceeded maximum limit of {self.max_bytes} bytes",
            ) from None
        response._content = content_bytes
        return content_bytes

    def _send_guarded(
        self,
        method: str,
        full_url: str,
        *,
        params: Mapping[str, Any] | None = None,
        data: Any = None,
        json: Any = None,
        headers: Mapping[str, str] | None = None,
        auth: Any = None,
    ) -> requests.Response:
        """Send one HTTP request through the SSRF guard and wrap it as a requests.Response.

        Args:
            method: HTTP method.
            full_url: Resolved absolute target URL.
            params: Optional query parameters to merge onto the URL.
            data: Optional form mapping, bytes, or string body.
            json: Optional JSON-serializable payload.
            headers: Optional request headers.
            auth: Optional HTTPBasicAuth or (username, password) tuple.

        Returns:
            Buffered requests.Response built from the GuardedResponse.

        Raises:
            GuardError: If the guard refuses the request, or it fails.
        """
        target_url = full_url
        if params:
            parts = urllib.parse.urlsplit(full_url)
            query_items: list[tuple[str, Any]] = list(
                urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
            )
            for key, value in params.items():
                if value is not None:
                    query_items.append((str(key), value))
            target_url = urllib.parse.urlunsplit(
                (
                    parts.scheme,
                    parts.netloc,
                    parts.path,
                    urllib.parse.urlencode(query_items, doseq=True),
                    parts.fragment,
                )
            )

        send_headers = dict(headers or {})
        if auth is not None and not any(k.lower() == "authorization" for k in send_headers):
            username: str | bytes | None = None
            password: str | bytes | None = None
            if isinstance(auth, HTTPBasicAuth):
                username, password = auth.username, auth.password
            elif isinstance(auth, tuple) and len(auth) == 2:
                username, password = auth
            if username is not None and password is not None:
                user_str = (
                    username.decode("utf-8") if isinstance(username, bytes) else str(username)
                )
                pass_str = (
                    password.decode("utf-8") if isinstance(password, bytes) else str(password)
                )
                encoded = base64.b64encode(f"{user_str}:{pass_str}".encode()).decode("ascii")
                send_headers["Authorization"] = f"Basic {encoded}"

        body_bytes: bytes | None
        if json is not None:
            body_bytes = json_lib.dumps(json).encode("utf-8")
            if not any(k.lower() == "content-type" for k in send_headers):
                send_headers["Content-Type"] = "application/json"
        elif isinstance(data, Mapping):
            body_bytes = urllib.parse.urlencode(data, doseq=True).encode("utf-8")
            if not any(k.lower() == "content-type" for k in send_headers):
                send_headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif isinstance(data, bytes):
            body_bytes = data
        elif isinstance(data, str):
            body_bytes = data.encode("utf-8")
        else:
            body_bytes = None

        policy = connector_egress_policy(self.connector, target_url)
        if not policy.allow_http and parse_target(target_url, allow_http=True).scheme == "http":
            raise GuardError(_PLAIN_HTTP)
        deadline = max(TOTAL_DEADLINE_SECONDS, self.timeout[0] + self.timeout[1] + 10.0)
        try:
            guarded_resp = guarded_request(
                method.upper(),
                target_url,
                max_bytes=self.max_bytes,
                headers=send_headers,
                body=body_bytes,
                allow_http=policy.allow_http,
                allow_private=policy.allow_private,
                timeout=self.timeout,
                total_deadline=deadline,
            )
        except GuardError as err:
            if err.reason == REASON_HOST_REFUSED and policy.allow_private:
                raise GuardError(_LINK_LOCAL) from None
            raise
        resp = requests.Response()
        resp.status_code = guarded_resp.status_code
        resp.headers = requests.structures.CaseInsensitiveDict(guarded_resp.headers)
        resp._content = guarded_resp.body
        resp.url = target_url
        resp.encoding = "utf-8"
        return resp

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
        authenticate: bool | None = None,
        token_fetcher: Callable[[str], tuple[str, int]] | None = None,
    ) -> requests.Response:
        """Send an HTTP request with allowlist checking, retries, and token management.

        The access token type is chosen per request path by token_type_for. Each token type is
        cached, sent and refreshed on its own.

        Args:
            method: HTTP method (GET, POST, etc.).
            path_or_url: Request path or full URL.
            params: Optional query parameters.
            data: Optional request body data.
            json: Optional JSON payload.
            headers: Optional request headers.
            auth: Optional HTTP auth tuple/handler (used by the token request itself).
            authenticate: Whether to attach an access token (defaults to True if a token fetcher
                is configured).
            token_fetcher: Override callable taking a token type and returning
                (access_token, expires_in).

        Returns:
            Buffered requests.Response object.

        Raises:
            ConnectorHttpError: On allowlist violation, timeouts, HTTP errors,
                or oversized response.
        """
        # 1. Allowlist verification before any network I/O
        self._verify_allowlist(method, path_or_url)
        endpoint = endpoint_template(method, path_or_url)

        full_url = self._resolve_url(path_or_url, endpoint=endpoint)
        req_headers = dict(headers or {})
        effective_fetcher = token_fetcher or self.token_fetcher

        if authenticate is None:
            authenticate = effective_fetcher is not None

        token_type = ""
        if authenticate:
            if not effective_fetcher:
                raise ValueError("Authentication requested but no token_fetcher configured")
            token_type = self.token_type_for(urllib.parse.urlsplit(path_or_url).path)
            token = self.get_access_token(token_type, effective_fetcher)
            req_headers["Authorization"] = _authorization_header(token_type, token)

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
                if self.session is None:
                    resp = self._send_guarded(
                        method=method.upper(),
                        full_url=full_url,
                        params=params,
                        data=data,
                        json=json,
                        headers=req_headers,
                        auth=auth,
                    )
                else:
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
            except GuardError as err:
                if err.reason == REASON_TOO_LARGE:
                    raise ConnectorHttpError(
                        "too_large",
                        message=f"Response size exceeded maximum limit of {self.max_bytes} bytes",
                        endpoint=endpoint,
                    ) from err
                if err.reason in (REASON_TRANSPORT, REASON_UNRESOLVABLE):
                    logger.warning(
                        "Guarded network error on %s %s: %s (attempt %d/%d)",
                        method.upper(),
                        _log_target(full_url),
                        err.reason,
                        attempt,
                        self.max_attempts,
                    )
                    if attempt < self.max_attempts:
                        time.sleep(self._calculate_backoff(attempt))
                        continue
                error_code, hint = _GUARD_FAILURES.get(
                    err.reason, _GUARD_FAILURES[REASON_TRANSPORT]
                )
                raise ConnectorHttpError(
                    error_code, message=hint, endpoint=endpoint, hint=hint
                ) from err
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
                    endpoint=endpoint,
                ) from err
            except requests.exceptions.RequestException as err:
                raise ConnectorHttpError(
                    "upstream_error",
                    message="Upstream request failed",
                    endpoint=endpoint,
                ) from err

            # A 401 means the token of this request's type was refused. Refresh that type only.
            if (
                resp.status_code == 401
                and authenticate
                and effective_fetcher
                and not refreshed_token
            ):
                logger.info(
                    "Received 401 from %s with a %s token, clearing that token and retrying",
                    _log_target(full_url),
                    token_type,
                )
                refreshed_token = True
                attempt -= 1  # a new token is no retry, so it uses up none of them
                self.invalidate_token_cache(token_type)
                new_token = self.get_access_token(token_type, effective_fetcher)
                req_headers["Authorization"] = _authorization_header(token_type, new_token)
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
                        endpoint=endpoint,
                    )
                raise ConnectorHttpError(
                    "upstream_error",
                    status_code=resp.status_code,
                    message=f"Upstream server error HTTP {resp.status_code}",
                    endpoint=endpoint,
                )

            if 300 <= resp.status_code < 400:
                raise ConnectorHttpError(
                    "upstream_error",
                    status_code=resp.status_code,
                    message="Upstream redirect refused; redirects are not followed",
                    endpoint=endpoint,
                )

            # Check status codes
            if resp.status_code == 401:
                raise ConnectorHttpError(
                    "auth_failed",
                    status_code=401,
                    message="Upstream authentication failed",
                    endpoint=endpoint,
                )
            if resp.status_code == 403:
                raise ConnectorHttpError(
                    "forbidden",
                    status_code=403,
                    message="Upstream access forbidden",
                    endpoint=endpoint,
                )
            if resp.status_code == 404:
                raise ConnectorHttpError(
                    "not_found",
                    status_code=404,
                    message="Upstream resource not found",
                    endpoint=endpoint,
                )
            if resp.status_code >= 400:
                raise ConnectorHttpError(
                    "upstream_error",
                    status_code=resp.status_code,
                    message=f"Upstream returned HTTP {resp.status_code}",
                    endpoint=endpoint,
                )

            # Read and buffer response content under max_bytes limit
            self._read_response(resp, endpoint=endpoint)
            return resp

        raise ConnectorHttpError(
            "upstream_error",
            message="Exhausted maximum retry attempts",
            endpoint=endpoint,
        )

    def get(
        self,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        authenticate: bool | None = None,
        token_fetcher: Callable[[str], tuple[str, int]] | None = None,
    ) -> requests.Response:
        """Send a GET request."""
        return self.request(
            "GET",
            path_or_url,
            params=params,
            headers=headers,
            authenticate=authenticate,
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
        authenticate: bool | None = None,
        token_fetcher: Callable[[str], tuple[str, int]] | None = None,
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
            authenticate=authenticate,
            token_fetcher=token_fetcher,
        )


__all__ = [
    "TOKEN_TYPE_BEARER",
    "TOKEN_TYPE_JWT",
    "ConnectorHttpClient",
    "ConnectorHttpError",
    "HTTPBasicAuth",
]
