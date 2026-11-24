"""Moodle login adapter for the third-party ``local_oauth2`` (Enovation) OIDC provider.

Spike findings (7.0, verified on Moodle 4.5.15+ and 5.3+, PostgreSQL, 2026-11):

* Paths on the Moodle root (the ``.php`` suffix is part of the URL): authorize
  ``/local/oauth2/login.php``, token ``/local/oauth2/token.php``, userinfo
  ``/local/oauth2/userinfo.php``, keys ``/local/oauth2/jwks.php``.
* The token response carries ``access_token, expires_in, id_token, scope, token_type`` and no
  refresh token. The ``id_token`` is RS256, its ``kid`` is in ``jwks.php``, ``iss`` is the Moodle
  ``wwwroot``, ``aud`` the client id, and ``nonce`` is echoed. ``sub`` is the Moodle user id, the
  same value as the LTI ``sub`` and the web-service ``id``.
* PKCE: a client with ``require_pkce=1`` refuses an authorize request without a challenge, and a
  missing or wrong verifier fails at the token endpoint.
* ``email_verified`` is ``emailstop == 0``, so it is true by default and proves nothing. This
  adapter never reads it, and Engage never links accounts by email.
* The first login of each user per client shows a consent screen that cannot be skipped.

Identity path: the ``id_token`` is verified (signature against ``jwks.php``, ``iss``, ``aud``,
``exp``, ``nonce``) and gives ``sub``. Userinfo is fetched only for display name, username and
email, and its ``sub`` must equal the verified one. The nonce is the PKCE challenge, so the
session binding needs no extra state: the challenge is recomputed from the verifier on exchange.
Neither the access token nor the id token is stored.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import jwt
import requests
from django.conf import settings
from django.core.cache import cache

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
JWKS_CACHE_TIMEOUT = 600
JWKS_NEGATIVE_CACHE_TIMEOUT = 60
SCOPE = "openid profile email"


class MoodleOAuthError(OAuthExchangeError):
    """Raised when the Moodle token exchange or id_token verification fails."""


def _http(
    method: str,
    url: str,
    *,
    data: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    guarded: bool = False,
) -> tuple[int, bytes]:
    """Send one request with timeouts, no redirects and a response size cap.

    Args:
        method: HTTP method.
        url: Absolute URL.
        data: Form fields for a POST body.
        headers: Extra request headers.
        guarded: When True, route the request through ``engage.http_guard.guarded_request``.

    Returns:
        The status code and the capped body.

    Raises:
        MoodleOAuthError: If the request fails or the body is too large.
    """
    if guarded:
        req_headers = dict(headers or {})
        body_bytes: bytes | None = None
        if data is not None:
            body_bytes = urlencode(data).encode("utf-8")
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
                body=body_bytes,
                allow_http=bool(settings.DEBUG),
                allow_private=allow_private,
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
            )
        except GuardError as exc:
            raise MoodleOAuthError(f"Moodle request failed: {exc.reason}") from exc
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
            body = read_capped_body(response.iter_content(8192), MAX_BODY_BYTES)
            return response.status_code, body
    except ResponseTooLarge as exc:
        raise MoodleOAuthError("Moodle response was too large.") from exc
    except requests.RequestException as exc:
        raise MoodleOAuthError(f"Moodle request failed: {type(exc).__name__}") from exc


def _json_object(body: bytes) -> dict[str, Any]:
    """Decode a JSON object body.

    Args:
        body: Raw response body.

    Returns:
        The decoded object.

    Raises:
        MoodleOAuthError: If the body is not a JSON object.
    """
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise MoodleOAuthError("Moodle returned a non-JSON response.") from exc
    if not isinstance(data, dict):
        raise MoodleOAuthError("Moodle returned an unexpected response.")
    return data


class MoodleOAuthAdapter:
    """OAuth2 authorization-code adapter for Moodle sites running ``local_oauth2``."""

    uses_pkce = True

    def verify_launch_subject(self, profile: Profile, pending: PendingLaunch) -> LaunchSubjectCheck:
        """Verify that Moodle's OAuth subject equals the LTI launch subject.

        Args:
            profile: Sanitized user profile returned by Moodle OAuth2.
            pending: Pending LTI launch awaiting binding.

        Returns:
            ``"verified"`` if subjects match, else ``"mismatch"``.
        """
        return "verified" if profile.external_user_id == pending.subject else "mismatch"

    def __init__(self, provider: LoginProvider) -> None:
        """Initialize the adapter.

        Args:
            provider: Moodle LoginProvider configuration.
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
    def backend_base_url(self) -> str:
        """Return the base URL used for server-to-server requests."""
        if self.provider.internal_base_url:
            return self.provider.internal_base_url.rstrip("/")
        return self.base_url

    @property
    def authorize_endpoint(self) -> str:
        """Return the browser-facing authorization URL."""
        return f"{self.base_url}/local/oauth2/login.php"

    @property
    def token_endpoint(self) -> str:
        """Return the token URL."""
        return f"{self.backend_base_url}/local/oauth2/token.php"

    @property
    def userinfo_endpoint(self) -> str:
        """Return the userinfo URL."""
        return f"{self.backend_base_url}/local/oauth2/userinfo.php"

    @property
    def jwks_endpoint(self) -> str:
        """Return the signing key URL."""
        return f"{self.backend_base_url}/local/oauth2/jwks.php"

    def authorize_url(
        self, state: str, code_challenge: str, redirect_uri: str, nonce: str | None = None
    ) -> str:
        """Build the authorization URL with PKCE S256 and a challenge-bound nonce.

        Args:
            state: Random state parameter.
            code_challenge: PKCE S256 challenge.
            redirect_uri: Registered callback URL.
            nonce: Optional OIDC nonce; defaults to the PKCE challenge.

        Returns:
            Fully formatted authorization URL.
        """
        query = urlencode(
            {
                "client_id": self.provider.client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "state": state,
                "scope": SCOPE,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                "nonce": nonce if nonce is not None else code_challenge,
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
        """Exchange an authorization code for a verified profile.

        Args:
            code: Authorization code from the callback.
            code_verifier: PKCE verifier matching the original challenge.
            redirect_uri: Callback URL used in the authorize request.
            expected_nonce: Optional explicit OIDC nonce; defaults to the PKCE-derived nonce.

        Returns:
            Profile whose ``external_user_id`` comes from the verified id_token.

        Raises:
            MoodleOAuthError: If the exchange, id_token verification or userinfo check fails.
        """
        secret = self.provider.client_secret
        if not secret:
            raise MoodleOAuthError("Moodle client secret is not configured.")
        status, body = _http(
            "POST",
            self.token_endpoint,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": self.provider.client_id,
                "client_secret": secret,
                "code_verifier": code_verifier,
            },
            headers={"Accept": "application/json"},
            guarded=self._use_guard,
        )
        if status != 200:
            logger.warning("Moodle token endpoint returned status %s", status)
            raise MoodleOAuthError("Moodle rejected the authorization code.")
        token_data = _json_object(body)
        id_token = token_data.get("id_token")
        access_token = token_data.get("access_token")
        if not isinstance(id_token, str) or not id_token:
            raise MoodleOAuthError("Token response did not contain an id_token.")
        claims = self._verify_id_token(id_token, code_verifier, expected_nonce=expected_nonce)
        subject = claims.get("sub")
        if not isinstance(subject, (str, int)) or isinstance(subject, bool) or not str(subject):
            raise MoodleOAuthError("The id_token has no subject.")
        subject_id = str(subject)
        info: dict[str, Any] = {}
        if isinstance(access_token, str) and access_token:
            info = self._fetch_userinfo(access_token, subject_id)
        username = str(info.get("preferred_username") or claims.get("preferred_username") or "")
        email = info.get("email") or claims.get("email") or None
        name = str(info.get("name") or claims.get("name") or username)
        return Profile(
            external_user_id=subject_id,
            username=username,
            email=email if isinstance(email, str) else None,
            name=name,
        )

    def _cache_key(self) -> str:
        """Return the JWKS cache key for this provider."""
        digest = hashlib.sha256(self.jwks_endpoint.lower().encode()).hexdigest()
        return f"engage:moodle-jwks:{digest}"

    def _fetch_jwks(self) -> dict[str, Any]:
        """Fetch the key set and cache it, caching failures briefly.

        Returns:
            JWKS dictionary, possibly with no keys.
        """
        try:
            status, body = _http("GET", self.jwks_endpoint, guarded=self._use_guard)
            data = _json_object(body) if status == 200 else {}
        except MoodleOAuthError:
            data = {}
        keys = data.get("keys")
        if not isinstance(keys, list) or not keys:
            cache.set(self._cache_key(), {"keys": []}, JWKS_NEGATIVE_CACHE_TIMEOUT)
            return {"keys": []}
        cache.set(self._cache_key(), data, JWKS_CACHE_TIMEOUT)
        return data

    @staticmethod
    def _find_key(jwks: dict[str, Any], kid: str | None) -> Any:
        """Return the matching verification key or None.

        Args:
            jwks: Key set.
            kid: Key id from the token header.

        Returns:
            Key object or None.
        """
        try:
            key_set = jwt.PyJWKSet.from_dict(jwks)
        except Exception:
            return None
        for key in key_set.keys:
            if (kid and key.key_id == kid) or (not kid and len(key_set.keys) == 1):
                return key.key
        return None

    def _verify_id_token(
        self,
        token: str,
        code_verifier: str,
        *,
        expected_nonce: str | None = None,
    ) -> dict[str, Any]:
        """Verify the id_token signature and claims.

        Args:
            token: Raw id_token.
            code_verifier: PKCE verifier; its S256 challenge is the expected nonce.
            expected_nonce: Optional explicit expected nonce, overriding the derived challenge.

        Returns:
            Verified claims.

        Raises:
            MoodleOAuthError: If any check fails.
        """
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise MoodleOAuthError("The id_token is malformed.") from exc
        kid = header.get("kid")
        cached = cache.get(self._cache_key())
        jwks: dict[str, Any] = cached if isinstance(cached, dict) and cached.get("keys") else {}
        key = self._find_key(jwks, kid) if jwks else None
        if key is None:
            key = self._find_key(self._fetch_jwks(), kid)  # unknown kid: refetch once
        if key is None:
            raise MoodleOAuthError("No matching Moodle signing key.")
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                issuer=self.base_url,
                audience=self.provider.client_id,
                options={"require": ["exp", "iss", "aud", "sub"]},
                leeway=30,
            )
        except jwt.PyJWTError as exc:
            logger.info("Moodle id_token rejected: %s", type(exc).__name__)
            raise MoodleOAuthError("The id_token could not be verified.") from exc
        if expected_nonce is None:
            digest = hashlib.sha256(code_verifier.encode("ascii", "ignore")).digest()
            expected_nonce = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        if claims.get("nonce") != expected_nonce:
            raise MoodleOAuthError("The id_token nonce does not match this sign-in.")
        return dict(claims)

    def _fetch_userinfo(self, access_token: str, subject: str) -> dict[str, Any]:
        """Fetch display attributes, requiring the same subject as the id_token.

        Args:
            access_token: Bearer token (never stored).
            subject: Subject verified from the id_token.

        Returns:
            Userinfo object, or an empty dict when the endpoint is unavailable.

        Raises:
            MoodleOAuthError: If userinfo names a different subject.
        """
        try:
            status, body = _http(
                "GET",
                self.userinfo_endpoint,
                headers={"Authorization": f"Bearer {access_token}"},
                guarded=self._use_guard,
            )
            data = _json_object(body) if status == 200 else {}
        except MoodleOAuthError:
            return {}
        if data and str(data.get("sub", "")) != subject:
            raise MoodleOAuthError("Userinfo subject does not match the id_token.")
        return data
