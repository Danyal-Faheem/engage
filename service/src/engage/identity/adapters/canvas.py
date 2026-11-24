"""OAuth2 login adapter for Canvas LMS."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import requests
from django.conf import settings

from engage.http_guard import GuardError, ResponseTooLarge, guarded_request, read_capped_body
from engage.identity.models import LoginProvider
from engage.lti.models import LTIRegistration

from .base import LaunchSubjectCheck, OAuthExchangeError, Profile

if TYPE_CHECKING:
    from engage.lti.models import PendingLaunch

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 10.0
MAX_BODY_BYTES = 256 * 1024


class CanvasOAuthError(OAuthExchangeError):
    """Raised when Canvas OAuth cannot establish a verified user identity."""


def _http(
    method: str,
    url: str,
    *,
    data: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    guarded: bool = False,
) -> tuple[int, bytes]:
    """Send one request with timeouts, no redirects, and a response size cap.

    Args:
        method: HTTP method.
        url: Absolute Canvas URL.
        data: Optional form body.
        headers: Optional request headers.
        guarded: When True, route the request through ``engage.http_guard.guarded_request``.

    Returns:
        HTTP status and bounded body bytes.

    Raises:
        CanvasOAuthError: If URL validation, transport, or response size checks fail.
    """
    if guarded:
        req_headers = dict(headers or {})
        body = urlencode(data).encode("utf-8") if data is not None else None
        if body is not None:
            req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        allow_private = bool(settings.DEBUG) and bool(
            getattr(settings, "ENGAGE_DR_ALLOW_PRIVATE_HOSTS", False)
        )
        try:
            guarded_resp = guarded_request(
                method,
                url,
                max_bytes=MAX_BODY_BYTES,
                headers=req_headers,
                body=body,
                allow_http=bool(settings.DEBUG),
                allow_private=allow_private,
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
            )
        except GuardError as exc:
            raise CanvasOAuthError(f"Canvas request failed ({exc.reason}).") from exc
        return guarded_resp.status_code, guarded_resp.body

    try:
        with requests.request(
            method,
            url,
            data=data,
            headers=headers,
            timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
            allow_redirects=False,
            stream=True,
        ) as response:
            resp_body = read_capped_body(response.iter_content(8192), MAX_BODY_BYTES)
            return response.status_code, resp_body
    except ResponseTooLarge as exc:
        raise CanvasOAuthError("Canvas response was too large.") from exc
    except requests.RequestException as exc:
        raise CanvasOAuthError(f"Canvas request failed: {type(exc).__name__}") from exc


def _json_object(body: bytes) -> dict[str, Any]:
    """Decode a JSON object response.

    Args:
        body: Response bytes.

    Returns:
        Decoded JSON object.

    Raises:
        CanvasOAuthError: If the body is not a JSON object.
    """
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise CanvasOAuthError("Canvas returned an invalid JSON response.") from exc
    if not isinstance(value, dict):
        raise CanvasOAuthError("Canvas returned an invalid JSON response.")
    return value


def _user_id(value: object) -> str:
    """Normalize Canvas's immutable numeric or string user ID without truncation."""
    if isinstance(value, bool) or not isinstance(value, str | int):
        raise CanvasOAuthError("Canvas did not return a valid user ID.")
    result = str(value)
    if not result or len(result) > 255 or any(ord(char) <= 0x20 for char in result):
        raise CanvasOAuthError("Canvas did not return a valid user ID.")
    return result


def _profile_value(value: object, max_length: int) -> str:
    """Return a trimmed, bounded profile string without control characters."""
    if not isinstance(value, str):
        return ""
    if any(ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F for char in value):
        return ""
    return value.strip()[:max_length]


class CanvasOAuthAdapter:
    """OAuth2 authorization-code adapter for a Canvas institution."""

    uses_pkce = False

    def verify_launch_subject(self, profile: Profile, pending: PendingLaunch) -> LaunchSubjectCheck:
        """Verify Canvas OAuth user ID against ``pending.lms_user_id`` when available.

        Args:
            profile: Sanitized user profile returned by Canvas OAuth2.
            pending: Pending LTI launch awaiting binding.

        Returns:
            ``"verified"`` when matched, ``"mismatch"`` on conflict, or ``"confirm_required"``
            when the launch carried no ``canvas_user_id`` custom parameter.
        """
        if pending.lms_user_id:
            return "verified" if profile.external_user_id == pending.lms_user_id else "mismatch"
        return "confirm_required"

    def __init__(self, provider: LoginProvider) -> None:
        """Initialize the adapter with a Canvas LoginProvider.

        Args:
            provider: Canvas LoginProvider configuration.
        """
        self.provider = provider
        self.base_url = provider.base_url.rstrip("/")
        if provider.internal_base_url:
            self._use_guard = False
        elif provider.client_secret_encrypted:
            self._use_guard = True
        else:
            self._use_guard = (
                not provider._state.adding
                and provider.lti_registrations.filter(
                    source=LTIRegistration.Source.DYNAMIC
                ).exists()
            )

    @property
    def authorize_endpoint(self) -> str:
        """Return the browser-facing Canvas OAuth authorization endpoint."""
        return f"{self.base_url}/login/oauth2/auth"

    @property
    def backend_base_url(self) -> str:
        """Return the Canvas base URL used for guarded server requests."""
        return (self.provider.internal_base_url or self.provider.base_url).rstrip("/")

    @property
    def token_endpoint(self) -> str:
        """Return the Canvas OAuth token endpoint."""
        return f"{self.backend_base_url}/login/oauth2/token"

    @property
    def profile_endpoint(self) -> str:
        """Return the Canvas current-user profile endpoint."""
        return f"{self.backend_base_url}/api/v1/users/self/profile"

    def authorize_url(
        self, state: str, code_challenge: str, redirect_uri: str, nonce: str | None = None
    ) -> str:
        """Build the authorization URL for Canvas's user-info scope.

        Args:
            state: Cryptographic state parameter.
            code_challenge: Unused because Canvas does not support PKCE for this flow.
            redirect_uri: Registered callback URL.
            nonce: Unused optional OIDC nonce.

        Returns:
            Fully formatted Canvas authorization URL.
        """
        query = urlencode(
            {
                "client_id": self.provider.client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "state": state,
                "scope": "/auth/userinfo",
            }
        )
        return f"{self.authorize_endpoint}?{query}"

    def exchange(
        self,
        code: str,
        code_verifier: str,
        redirect_uri: str,
        *,
        expected_nonce: str | None = None,
    ) -> Profile:
        """Exchange a code and return the immutable Canvas user ID with optional profile data.

        Args:
            code: Authorization code from the callback.
            code_verifier: Ignored because Canvas does not support PKCE for this flow.
            redirect_uri: Callback URL used in the authorization request.
            expected_nonce: Unused optional OIDC nonce.

        Returns:
            A normalized Canvas Profile.

        Raises:
            CanvasOAuthError: If the code exchange or immutable user ID is invalid.
        """
        if not self.provider.client_secret:
            raise CanvasOAuthError("Canvas client secret is not configured.")
        status, body = _http(
            "POST",
            self.token_endpoint,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": self.provider.client_id,
                "client_secret": self.provider.client_secret,
            },
            headers={"Accept": "application/json"},
            guarded=self._use_guard,
        )
        if status != 200:
            logger.warning("Canvas token endpoint returned status %s", status)
            raise CanvasOAuthError("Canvas rejected the authorization code.")
        token_data = _json_object(body)
        token_user = token_data.get("user")
        if not isinstance(token_user, dict):
            raise CanvasOAuthError("Canvas token response did not contain a user.")
        external_user_id = _user_id(token_user.get("id"))

        profile: dict[str, Any] = {}
        access_token = token_data.get("access_token")
        if isinstance(access_token, str) and access_token:
            profile = self._fetch_profile(access_token)
        if profile and _user_id(profile.get("id")) != external_user_id:
            raise CanvasOAuthError("Canvas profile ID conflicts with the token response.")

        username = _profile_value(profile.get("login_id"), 255)
        email = _profile_value(profile.get("primary_email"), 254) or None
        name = _profile_value(profile.get("name"), 255) or _profile_value(
            token_user.get("name"), 255
        )
        return Profile(
            external_user_id=external_user_id,
            username=username,
            email=email,
            name=name or username or "Canvas user",
        )

    def _fetch_profile(self, access_token: str) -> dict[str, Any]:
        """Fetch optional profile fields; the token response remains the ID authority.

        Args:
            access_token: Short-lived Canvas access token.

        Returns:
            Profile object, or an empty dict when enrichment is unavailable.
        """
        try:
            status, body = _http(
                "GET",
                self.profile_endpoint,
                headers={"Accept": "application/json", "Authorization": f"Bearer {access_token}"},
                guarded=self._use_guard,
            )
            if status != 200:
                return {}
            return _json_object(body)
        except CanvasOAuthError:
            return {}
