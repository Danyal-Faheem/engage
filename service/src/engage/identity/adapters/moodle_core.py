"""Moodle login adapter for Moodle 5.3+ core OAuth 2, with no ``local_oauth2`` plugin.

Verified on Moodle 5.3.1 (weekly release) against PostgreSQL with a full authorization-code run,
F4, 2026-12:

* Endpoints sit in the router's ``/r.php/oauth2`` group: authorize at ``/r.php/oauth2/authorize``
  and token at ``/r.php/oauth2/token``. A confidential client must send PKCE S256.
* The token response carries ``access_token``, ``refresh_token``, ``expires_in`` and
  ``token_type``. There is no id_token, no userinfo endpoint and no published signing key.
* ``access_token`` is an RS256 JWT issued by the site's League OAuth2 Server. Its ``sub`` is the
  numeric Moodle user id, ``aud`` is the client id and ``scopes`` lists the granted scopes.
* Engage does not need the site's key. It confirms ``sub`` with the server itself:
  ``GET /r.php/api/rest/v2/user/{sub}/preferences`` with the bearer token answers 200 only when
  ``sub`` is the token's own user, because the server checks the signature, expiry and revocation
  and then ``check_user`` compares ``{sub}`` with the signed-in user. Any other answer is refused.

Limits: the scope ``core_user:user:read:self`` must be granted to the client by a Moodle
administrator. Core exposes no name or email through that scope, so the profile carries neither
and the display name falls back to the site's default. Connectors are not covered here.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import jwt

from engage.identity.models import LoginProvider
from engage.lti.models import LTIRegistration

from .base import LaunchSubjectCheck, OAuthExchangeError, Profile
from .moodle import MoodleOAuthError, _http, _json_object

if TYPE_CHECKING:
    from engage.lti.models import PendingLaunch

logger = logging.getLogger(__name__)

SCOPE = "core_user:user:read:self"
AUTHORIZE_PATH = "/r.php/oauth2/authorize"
TOKEN_PATH = "/r.php/oauth2/token"
PREFERENCES_PATH = "/r.php/api/rest/v2/user/{user}/preferences"
CLOCK_LEEWAY_SECONDS = 30


class MoodleCoreOAuthError(OAuthExchangeError):
    """Raised when the Moodle core token exchange or the identity check fails."""


def _request(
    method: str,
    url: str,
    *,
    data: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    guarded: bool = False,
) -> tuple[int, bytes]:
    """Send one request through the shared Moodle transport, mapping its errors.

    Args:
        method: HTTP method.
        url: Absolute URL.
        data: Form fields for a POST body.
        headers: Extra request headers.
        guarded: Route the request through the SSRF guard.

    Returns:
        The status code and the capped body.

    Raises:
        MoodleCoreOAuthError: If the request fails or the body is too large.
    """
    try:
        return _http(method, url, data=data, headers=headers, guarded=guarded)
    except MoodleOAuthError as exc:
        raise MoodleCoreOAuthError(str(exc)) from exc


def _claims_of(access_token: str) -> dict[str, Any]:
    """Read the claims of the token that the token endpoint returned to this client.

    The signature is not checked here: the identity check against the server does that job.

    Args:
        access_token: The JWT from the token response.

    Returns:
        The claims object.

    Raises:
        MoodleCoreOAuthError: If the token is not a JWT.
    """
    try:
        claims = jwt.decode(access_token, options={"verify_signature": False})
    except jwt.PyJWTError as exc:
        raise MoodleCoreOAuthError("Moodle returned an access token that is not a JWT.") from exc
    return dict(claims)


class MoodleCoreOAuthAdapter:
    """OAuth2 authorization-code adapter for Moodle 5.3+ core OAuth 2 (kind ``moodle_core``)."""

    uses_pkce = True

    def __init__(self, provider: LoginProvider) -> None:
        """Initialize the adapter.

        Args:
            provider: Moodle core LoginProvider configuration.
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
    def token_endpoint(self) -> str:
        """Return the token URL."""
        return f"{self.backend_base_url}{TOKEN_PATH}"

    def verify_launch_subject(self, profile: Profile, pending: PendingLaunch) -> LaunchSubjectCheck:
        """Verify that the Moodle user id equals the LTI launch subject.

        Args:
            profile: Profile returned by this adapter.
            pending: Pending LTI launch awaiting binding.

        Returns:
            ``"verified"`` if the subjects match, else ``"mismatch"``.
        """
        return "verified" if profile.external_user_id == pending.subject else "mismatch"

    def authorize_url(
        self, state: str, code_challenge: str, redirect_uri: str, nonce: str | None = None
    ) -> str:
        """Build the authorization URL with PKCE S256.

        Core issues no nonce, so ``nonce`` is ignored. The PKCE verifier binds the code to this
        sign-in instead.

        Args:
            state: Random state parameter.
            code_challenge: PKCE S256 challenge.
            redirect_uri: Registered callback URL.
            nonce: Unused.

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
            }
        )
        return f"{self.base_url}{AUTHORIZE_PATH}?{query}"

    def exchange(
        self,
        code: str,
        code_verifier: str,
        redirect_uri: str,
        *,
        expected_nonce: str | None = None,
    ) -> Profile:
        """Exchange an authorization code for a Moodle user id that the server has confirmed.

        Args:
            code: Authorization code from the callback.
            code_verifier: PKCE verifier matching the original challenge.
            redirect_uri: Callback URL used in the authorize request.
            expected_nonce: Unused, because core issues no nonce.

        Returns:
            Profile whose ``external_user_id`` is the confirmed Moodle user id. Name and email
            are empty.

        Raises:
            MoodleCoreOAuthError: If the exchange, the token checks or the identity check fails.
        """
        secret = self.provider.client_secret
        if not secret:
            raise MoodleCoreOAuthError("Moodle client secret is not configured.")
        status, body = _request(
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
            logger.warning("Moodle core token endpoint returned status %s", status)
            raise MoodleCoreOAuthError("Moodle rejected the authorization code.")
        try:
            token_data = _json_object(body)
        except MoodleOAuthError as exc:
            raise MoodleCoreOAuthError(str(exc)) from exc
        access_token = token_data.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise MoodleCoreOAuthError("The token response did not contain an access token.")
        subject = self._confirmed_subject(access_token)
        return Profile(external_user_id=subject, username="", email=None, name="")

    def _confirmed_subject(self, access_token: str) -> str:
        """Check the token's claims, then ask Moodle to confirm that its subject is the user.

        Args:
            access_token: The JWT returned by the token endpoint for this sign-in.

        Returns:
            The numeric Moodle user id, as a string.

        Raises:
            MoodleCoreOAuthError: If a claim is wrong or Moodle does not confirm the subject.
        """
        claims = _claims_of(access_token)
        subject = claims.get("sub")
        if (
            not isinstance(subject, str)
            or not subject.isascii()
            or not subject.isdigit()
            or int(subject) < 1
        ):
            # Id 0 is the system account, which a token without a user carries.
            raise MoodleCoreOAuthError("The access token does not name a Moodle user.")
        audience = claims.get("aud")
        client_id = self.provider.client_id
        if audience != client_id and not (isinstance(audience, list) and client_id in audience):
            raise MoodleCoreOAuthError("The access token was issued to another client.")
        scopes = claims.get("scopes")
        if not isinstance(scopes, list) or SCOPE not in scopes:
            raise MoodleCoreOAuthError("The access token does not grant the identity scope.")
        expires = claims.get("exp")
        if not isinstance(expires, int | float) or expires < time.time() - CLOCK_LEEWAY_SECONDS:
            raise MoodleCoreOAuthError("The access token has expired.")
        status, _body = _request(
            "GET",
            f"{self.backend_base_url}{PREFERENCES_PATH.format(user=subject)}",
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            guarded=self._use_guard,
        )
        if status != 200:
            logger.info("Moodle core did not confirm the signed-in user (status %s)", status)
            raise MoodleCoreOAuthError("Moodle did not confirm the sign-in.")
        return subject
