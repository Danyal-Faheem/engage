"""LTI Advantage OAuth 2.0 client-credentials token client and service HTTP wrapper."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlencode, urlsplit

import jwt
import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from engage.http_guard import (
    _DEFAULT_PORTS,
    _HOST_PATTERN,
    STREAM_CHUNK_SIZE,
    GuardError,
    ResponseTooLarge,
    _is_ip_literal,
    check_declared_length,
    guarded_request,
    normalize_site_url,
    origin_of,
    read_capped_body,
    url_is_under_site,
)
from engage.identity.models import LoginProvider

from .models import LTIRegistration, ToolKey
from .services import _matches_issuer_site, _parse_url_origin
from .tool_keys import (
    MissingToolKeyError,
    UnreadableToolKeyError,
    get_active_tool_key,
    signing_key,
)

ASSERTION_TTL_SECONDS = 300
TOKEN_RESPONSE_MAX_BYTES = 64 * 1024
DEFAULT_SERVICE_MAX_BYTES = 2 * 1024 * 1024
MAX_SERVICE_URL_LENGTH = 1000
TOKEN_TIMEOUT: tuple[float, float] = (5.0, 10.0)
SERVICE_TIMEOUT: tuple[float, float] = (5.0, 15.0)
TOTAL_MANUAL_DEADLINE_SECONDS = 30.0
CLIENT_ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"


class _ManualDeadlineExceededError(Exception):
    """Internal signal that a manual requests.Session call exceeded the wall-clock deadline."""


class LTIAdvantageError(Exception):
    """Raised when an LTI Advantage service configuration check or HTTP call fails."""

    def __init__(self, code: str, status_code: int | None = None, detail: str = "") -> None:
        """Initialize the error without secret material.

        Args:
            code: Stable error code identifying the failure reason.
            status_code: Optional HTTP status code from the platform.
            detail: Optional safe human-readable detail (never assertions, tokens, or keys).
        """
        self.code = code
        self.status_code = status_code
        self.detail = detail
        super().__init__(str(self))

    def __str__(self) -> str:
        """Format a safe error description without secrets."""
        base = f"{self.code} ({self.status_code})" if self.status_code is not None else self.code
        return f"{base}: {self.detail}" if self.detail else base

    def __repr__(self) -> str:
        """Return a safe debug representation without secrets."""
        return f"{type(self).__name__}(code={self.code!r}, status_code={self.status_code!r})"


class LTIAdvantageTokenError(LTIAdvantageError):
    """Raised when acquiring or validating an OAuth 2.0 service access token fails."""


@dataclass(frozen=True)
class AdvantageResponse:
    """Bounded HTTP response from an LTI Advantage service endpoint."""

    status_code: int
    headers: dict[str, str]
    body: bytes


def _allow_http() -> bool:
    """Return whether plain HTTP service URLs are allowed in this environment."""
    return bool(settings.DEBUG)


def _allow_private() -> bool:
    """Return whether private/loopback addresses are allowed for guarded dynamic requests."""
    return bool(settings.DEBUG and getattr(settings, "ENGAGE_DR_ALLOW_PRIVATE_HOSTS", False))


def _uses_guarded_transport(registration: LTIRegistration) -> bool:
    """Return whether outbound calls for ``registration`` must go through the SSRF guard."""
    return registration.source == LTIRegistration.Source.DYNAMIC


def _fold_headers(raw_items: Any) -> dict[str, str]:
    """Fold header pairs into a lowercased dict, joining repeated keys with ``', '``."""
    folded: dict[str, str] = {}
    for key, value in raw_items:
        lower_key = str(key).lower()
        str_value = str(value)
        if lower_key in folded:
            folded[lower_key] = f"{folded[lower_key]}, {str_value}"
        else:
            folded[lower_key] = str_value
    return folded


def _requests_response_headers(response: requests.Response) -> dict[str, str]:
    """Extract and fold response headers from a ``requests.Response``."""
    raw = getattr(response, "raw", None)
    raw_headers = getattr(raw, "headers", None)
    if raw_headers is not None and hasattr(raw_headers, "items"):
        return _fold_headers(raw_headers.items())
    return _fold_headers(response.headers.items())


@sensitive_variables("key", "assertion")
def build_client_assertion(
    registration: LTIRegistration, *, tool_key: ToolKey | None = None
) -> str:
    """Construct and sign an RS256 OAuth 2.0 JWT client assertion for ``registration``.

    Args:
        registration: The LTI platform registration requesting a service token.
        tool_key: Optional signing key; defaults to the active ``ToolKey``.

    Returns:
        Signed compact RS256 JWT assertion string.

    Raises:
        LTIAdvantageTokenError: If ``auth_token_url`` or ``client_id`` is blank, no active
            ``ToolKey`` is configured, or the key cannot be decrypted.
    """
    token_url = registration.auth_token_url
    if not isinstance(token_url, str) or not token_url.strip():
        raise LTIAdvantageTokenError(
            "missing_token_url", detail="Registration has no auth_token_url."
        )
    if not registration.client_id:
        raise LTIAdvantageTokenError("missing_client_id", detail="Registration has no client_id.")

    try:
        key = tool_key or get_active_tool_key()
        private_key = signing_key(key)
    except UnreadableToolKeyError:
        # Not no_active_tool_key, which fails a grade job at once. A wrong ENGAGE_SECRETS_KEY is
        # fixed on the server, so grade jobs get their usual retries.
        raise LTIAdvantageTokenError(
            "tool_key_unreadable", detail="The LTI tool signing key cannot be decrypted."
        ) from None
    except MissingToolKeyError:
        raise LTIAdvantageTokenError(
            "no_active_tool_key", detail="No active LTI tool signing key is configured."
        ) from None

    iat = int(timezone.now().timestamp())
    payload: dict[str, Any] = {
        "iss": registration.client_id,
        "sub": registration.client_id,
        "aud": token_url,
        "iat": iat,
        "exp": iat + ASSERTION_TTL_SECONDS,
        "jti": secrets.token_urlsafe(16),
    }
    assertion = jwt.encode(
        payload,
        private_key,
        algorithm="RS256",
        headers={"kid": key.kid, "alg": "RS256", "typ": "JWT"},
    )
    return str(assertion)


def is_allowed_service_url(url: str, registration: LTIRegistration) -> bool:
    """Validate an LTI Advantage NRPS or AGS service URL against ``registration``.

    Args:
        url: Candidate service URL from LTI launch claims or pagination headers.
        registration: Target ``LTIRegistration`` constraining allowed origins.

    Returns:
        ``True`` if the URL is well-formed, within length bounds, uses HTTPS (or HTTP only when
        ``allow_http`` is enabled and the matched origin itself uses HTTP), and matches the
        registration's allowed sites/origins; ``False`` otherwise.
    """
    if (
        not isinstance(url, str)
        or not url
        or len(url) > MAX_SERVICE_URL_LENGTH
        or any(ord(ch) <= 0x20 or ord(ch) == 0x7F or ch.isspace() or ch == "\\" for ch in url)
        or "#" in url
    ):
        return False

    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return False

    scheme = parsed.scheme.lower()
    if (
        scheme not in _DEFAULT_PORTS
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
        or not parsed.hostname
        or port == 0
        or parsed.fragment
    ):
        return False

    if any(seg == ".." for seg in unquote(parsed.path).split("/")):
        return False

    try:
        host = parsed.hostname.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return False
    if not host or (not _HOST_PATTERN.fullmatch(host) and not _is_ip_literal(host)):
        return False

    effective_port = port or _DEFAULT_PORTS[scheme]
    allow_http = _allow_http()

    iss_origin: tuple[str, str, int | None] | None = None
    try:
        normalized_issuer = normalize_site_url(registration.issuer)
        iss_origin = origin_of(normalized_issuer)
    except ValueError:
        normalized_issuer = ""

    if iss_origin is not None:
        issuer_err = _matches_issuer_site(
            url,
            ret_scheme=scheme,
            ret_host=host,
            ret_port=effective_port,
            normalized_issuer=normalized_issuer,
            iss_origin=iss_origin,
            allow_http=allow_http,
        )
        if issuer_err is None:
            return True

    candidate_sites: list[tuple[str, bool]] = [
        (registration.auth_login_url, False),
        (registration.auth_token_url, False),
        (registration.platform_jwks_url, False),
    ]
    if (
        getattr(registration, "login_provider_id", None) is not None
        and registration.login_provider is not None
        and registration.login_provider.kind in LoginProvider.LMS_KINDS
        and registration.login_provider.base_url
    ):
        candidate_sites.append((registration.login_provider.base_url, True))

    for candidate, enforce_subpath in candidate_sites:
        if not candidate:
            continue
        cand_origin = _parse_url_origin(candidate)
        if cand_origin is None or (iss_origin is not None and cand_origin == iss_origin):
            continue
        if scheme == "http" and not (allow_http and cand_origin[0] == "http"):
            continue
        if (scheme, host, effective_port) == cand_origin:
            if enforce_subpath and not url_is_under_site(url, candidate):
                continue
            return True

    raw_origins = getattr(registration, "allowed_service_origins", None)
    if isinstance(raw_origins, list):
        for entry in raw_origins:
            if not isinstance(entry, str) or not entry:
                continue
            try:
                normalized_entry = normalize_site_url(entry)
            except ValueError:
                continue
            if urlsplit(normalized_entry).path:
                continue
            entry_origin = origin_of(normalized_entry)
            if scheme == "http" and not (allow_http and entry_origin[0] == "http"):
                continue
            if (scheme, host, effective_port) == entry_origin:
                return True

    return False


def _normalize_scopes(scopes: Sequence[str]) -> tuple[str, ...]:
    """Deduplicate, strip, and sort requested OAuth 2.0 scopes."""
    cleaned = tuple(sorted({s.strip() for s in scopes if isinstance(s, str) and s.strip()}))
    if not cleaned:
        raise LTIAdvantageTokenError("missing_scopes", detail="At least one scope is required.")
    return cleaned


def _token_cache_key(
    registration: LTIRegistration, token_url: str, sorted_scopes: tuple[str, ...]
) -> str:
    """Build the cache key scoped to registration, issuer, client, token URL, and scopes."""
    scope_digest = hashlib.sha256(" ".join(sorted_scopes).encode("utf-8")).hexdigest()
    target_digest = hashlib.sha256(
        f"{registration.issuer}\0{registration.client_id}\0{token_url}".encode()
    ).hexdigest()[:16]
    return f"engage:lti:adv_token:{registration.pk}:{target_digest}:{scope_digest}"


def _parse_expires_in(raw: Any) -> int:
    """Parse ``expires_in`` defensively, defaulting to 60 seconds when missing or invalid."""
    if isinstance(raw, bool):
        return 60
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.isdigit():
            return int(stripped)
    return 60


def _validate_granted_scope(data: dict[str, Any], sorted_scopes: tuple[str, ...]) -> None:
    """Verify the granted ``scope`` field in an OAuth 2.0 token response when present."""
    if "scope" not in data or data["scope"] is None:
        return
    raw_scope = data["scope"]
    if not isinstance(raw_scope, str):
        raise LTIAdvantageTokenError(
            "invalid_scope", detail="Token response scope must be a string."
        )
    granted = set(raw_scope.split())
    if not granted:
        raise LTIAdvantageTokenError(
            "missing_granted_scope", detail="Token response granted no scopes."
        )
    if len(sorted_scopes) == 1:
        if sorted_scopes[0] not in granted:
            raise LTIAdvantageTokenError(
                "scope_mismatch", detail="Token response did not grant the requested scope."
            )
    elif not (set(sorted_scopes) & granted):
        raise LTIAdvantageTokenError(
            "scope_mismatch", detail="Token response did not grant any requested scope."
        )


@sensitive_variables("headers", "body", "url")
def _send_manual_request(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str],
    body: bytes | None,
    max_bytes: int,
    timeout: tuple[float, float],
) -> tuple[int, dict[str, str], bytes]:
    """Send one bounded, non-redirecting request through a ``requests.Session``."""
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not parsed.netloc:
        raise LTIAdvantageError("invalid_url", detail="Target URL is invalid.")
    if scheme == "http" and not _allow_http():
        raise LTIAdvantageError("invalid_url", detail="Target URL must use HTTPS.")

    deadline = time.monotonic() + TOTAL_MANUAL_DEADLINE_SECONDS
    with requests.Session() as session:
        session.trust_env = False
        try:
            response = session.request(
                method,
                url,
                headers=dict(headers),
                data=body,
                timeout=timeout,
                allow_redirects=False,
                stream=True,
            )
        except requests.RequestException:
            raise LTIAdvantageError(
                "service_request_failed", detail="Outbound LTI service request failed."
            ) from None

        try:
            if time.monotonic() > deadline:
                raise LTIAdvantageError(
                    "service_request_failed",
                    detail="Outbound LTI service request exceeded deadline.",
                )
            status_code = int(response.status_code)
            if 300 <= status_code < 400:
                raise LTIAdvantageError(
                    "service_redirect",
                    status_code=status_code,
                    detail="LTI service endpoint attempted a redirect.",
                )
            resp_headers = _requests_response_headers(response)

            def _timed_chunks() -> Iterator[bytes]:
                for chunk in response.iter_content(chunk_size=STREAM_CHUNK_SIZE):
                    if time.monotonic() > deadline:
                        raise _ManualDeadlineExceededError()
                    yield chunk

            try:
                check_declared_length(resp_headers.get("content-length"), max_bytes)
                if response._content is not False and response._content is not None:
                    if len(response._content) > max_bytes:
                        raise ResponseTooLarge(max_bytes)
                    resp_body = bytes(response._content)
                elif response.raw is None:
                    resp_body = b""
                else:
                    resp_body = read_capped_body(_timed_chunks(), max_bytes)
            except _ManualDeadlineExceededError:
                raise LTIAdvantageError(
                    "service_request_failed",
                    detail="Reading LTI service response exceeded deadline.",
                ) from None
            except ResponseTooLarge:
                if status_code >= 400:
                    resp_body = b""
                else:
                    raise LTIAdvantageError(
                        "response_too_large",
                        status_code=status_code,
                        detail="LTI service response exceeded size cap.",
                    ) from None
            except requests.RequestException:
                raise LTIAdvantageError(
                    "service_request_failed", detail="Reading LTI service response failed."
                ) from None
        finally:
            if response.raw is not None:
                response.close()
    return status_code, resp_headers, resp_body


@sensitive_variables("assertion", "access_token", "encoded_body")
def fetch_service_token(
    registration: LTIRegistration,
    scopes: Sequence[str],
    *,
    force_refresh: bool = False,
) -> str:
    """Obtain an OAuth 2.0 Bearer access token for LTI Advantage services.

    Args:
        registration: Enabled ``LTIRegistration`` to authenticate as.
        scopes: One or more LTI Advantage OAuth 2.0 scope URIs.
        force_refresh: When ``True``, evict any cached token before requesting a fresh one.

    Returns:
        OAuth 2.0 Bearer access token string.

    Raises:
        LTIAdvantageTokenError: If the registration is disabled, configuration or scopes are
            missing, the platform rejects the token request, or the response is invalid.
    """
    if not registration.enabled:
        raise LTIAdvantageTokenError(
            "registration_disabled", detail="LTI registration is disabled."
        )

    token_url = registration.auth_token_url
    if not isinstance(token_url, str) or not token_url.strip():
        raise LTIAdvantageTokenError(
            "missing_token_url", detail="Registration has no auth_token_url."
        )

    sorted_scopes = _normalize_scopes(scopes)
    cache_key = _token_cache_key(registration, token_url, sorted_scopes)
    if force_refresh:
        cache.delete(cache_key)
    else:
        cached = cache.get(cache_key)
        if isinstance(cached, str) and cached:
            return cached

    assertion = build_client_assertion(registration)
    encoded_body = urlencode(
        {
            "grant_type": "client_credentials",
            "client_assertion_type": CLIENT_ASSERTION_TYPE,
            "client_assertion": assertion,
            "scope": " ".join(sorted_scopes),
        }
    ).encode("utf-8")
    req_headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    }

    if _uses_guarded_transport(registration):
        try:
            guarded = guarded_request(
                "POST",
                token_url,
                max_bytes=TOKEN_RESPONSE_MAX_BYTES,
                headers=req_headers,
                body=encoded_body,
                allow_http=_allow_http(),
                allow_private=_allow_private(),
                timeout=TOKEN_TIMEOUT,
            )
        except (GuardError, ResponseTooLarge):
            raise LTIAdvantageTokenError(
                "token_request_failed", detail="Token endpoint request failed."
            ) from None
        status_code = guarded.status_code
        resp_body = guarded.body
    else:
        try:
            status_code, _headers, resp_body = _send_manual_request(
                "POST",
                token_url,
                headers=req_headers,
                body=encoded_body,
                max_bytes=TOKEN_RESPONSE_MAX_BYTES,
                timeout=TOKEN_TIMEOUT,
            )
        except LTIAdvantageError as err:
            raise LTIAdvantageTokenError(
                err.code if err.code != "service_request_failed" else "token_request_failed",
                status_code=err.status_code,
                detail=err.detail,
            ) from None

    if status_code not in {200, 201}:
        raise LTIAdvantageTokenError(
            "token_rejected",
            status_code=status_code,
            detail=f"Token endpoint returned HTTP {status_code}.",
        )

    try:
        data = json.loads(resp_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise LTIAdvantageTokenError(
            "invalid_token_response",
            status_code=status_code,
            detail="Token endpoint did not return valid JSON.",
        ) from None
    if not isinstance(data, dict):
        raise LTIAdvantageTokenError(
            "invalid_token_response",
            status_code=status_code,
            detail="Token endpoint response must be a JSON object.",
        )

    access_token = data.get("access_token")
    if not isinstance(access_token, str) or not access_token.strip():
        raise LTIAdvantageTokenError(
            "missing_access_token",
            status_code=status_code,
            detail="Token response did not include a usable access_token.",
        )

    _validate_granted_scope(data, sorted_scopes)

    expires_in = _parse_expires_in(data.get("expires_in"))
    ttl = min(max(0, expires_in - 30), 3300)
    if ttl >= 5:
        cache.set(cache_key, access_token, timeout=ttl)

    return access_token


@sensitive_variables("token", "req_headers")
def advantage_request(
    registration: LTIRegistration,
    method: str,
    url: str,
    *,
    scopes: Sequence[str],
    headers: Mapping[str, str] | None = None,
    json_body: Any = None,
    max_bytes: int = DEFAULT_SERVICE_MAX_BYTES,
) -> AdvantageResponse:
    """Issue an authenticated HTTP request to an allowed LTI Advantage service URL.

    Automatically fetches/caches an OAuth 2.0 service token and retries once on HTTP 401 after
    evicting and refreshing the cached token.

    Args:
        registration: Enabled ``LTIRegistration`` authorizing the call.
        method: HTTP method (e.g. ``"GET"``, ``"POST"``).
        url: Target NRPS or AGS service URL, validated via ``is_allowed_service_url``.
        scopes: Scopes required for this service call.
        headers: Optional extra request headers (any caller ``Authorization`` is replaced).
        json_body: Optional JSON-serializable payload.
        max_bytes: Maximum allowed response body size in bytes.

    Returns:
        Bounded ``AdvantageResponse`` with lowercased, comma-folded headers.

    Raises:
        LTIAdvantageTokenError: If token acquisition fails or the registration is disabled.
        LTIAdvantageError: If the URL is disallowed or the outbound HTTP request fails.
    """
    if not registration.enabled:
        raise LTIAdvantageTokenError(
            "registration_disabled", detail="LTI registration is disabled."
        )
    if not is_allowed_service_url(url, registration):
        raise LTIAdvantageError(
            "disallowed_service_url", detail="Service URL is not allowed for this registration."
        )

    base_headers: dict[str, str] = {
        str(k): str(v) for k, v in (headers or {}).items() if str(k).lower() != "authorization"
    }
    if not any(k.lower() == "accept" for k in base_headers):
        base_headers["Accept"] = "application/json"

    body_bytes: bytes | None = None
    if json_body is not None:
        body_bytes = json.dumps(json_body).encode("utf-8")
        if not any(k.lower() == "content-type" for k in base_headers):
            base_headers["Content-Type"] = "application/json"

    @sensitive_variables("bearer_token", "req_headers")
    def _dispatch(bearer_token: str) -> AdvantageResponse:
        req_headers = {**base_headers, "Authorization": f"Bearer {bearer_token}"}
        if _uses_guarded_transport(registration):
            try:
                guarded = guarded_request(
                    method,
                    url,
                    max_bytes=max_bytes,
                    headers=req_headers,
                    body=body_bytes,
                    allow_http=_allow_http(),
                    allow_private=_allow_private(),
                    timeout=SERVICE_TIMEOUT,
                )
            except ResponseTooLarge:
                raise LTIAdvantageError(
                    "response_too_large",
                    detail="LTI service response exceeded maximum allowed size.",
                ) from None
            except GuardError:
                raise LTIAdvantageError(
                    "service_request_failed", detail="LTI service request failed."
                ) from None
            return AdvantageResponse(
                status_code=guarded.status_code,
                headers=dict(guarded.headers),
                body=guarded.body,
            )

        status_code, resp_headers, resp_body = _send_manual_request(
            method,
            url,
            headers=req_headers,
            body=body_bytes,
            max_bytes=max_bytes,
            timeout=SERVICE_TIMEOUT,
        )
        return AdvantageResponse(
            status_code=status_code,
            headers=resp_headers,
            body=resp_body,
        )

    token = fetch_service_token(registration, scopes)
    response = _dispatch(token)
    if response.status_code == 401:
        token = fetch_service_token(registration, scopes, force_refresh=True)
        response = _dispatch(token)
    return response
