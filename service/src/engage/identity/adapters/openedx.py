"""Open edX OAuth2 client adapter implementing authorization and token exchange."""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import jwt
import requests
from authlib.integrations.requests_client import OAuth2Session
from django.core.cache import cache

from engage.identity.models import LoginProvider

from .base import LaunchSubjectCheck, OAuthExchangeError, Profile

if TYPE_CHECKING:
    from engage.lti.models import PendingLaunch

logger = logging.getLogger(__name__)


class OpenEdxOAuthError(OAuthExchangeError):
    """Exception raised when Open edX OAuth2 exchange or verification fails."""


class OpenEdxOAuthAdapter:
    """OAuth2 adapter for Open edX platforms supporting PKCE, JWKS, and API fallback.

    The token request asks for a JWT access token (token_type=jwt). If that JWT verifies
    against the platform JWKS ({base_url}/auth/jwks.json, 10-minute cache with 60-second negative
    cache), its claims give the profile. Otherwise the profile comes from the User API:
    GET /api/user/v1/me returns only the username, so the numeric id, email and name are read
    from GET /api/user/v1/accounts/{username}.
    """

    JWKS_CACHE_TIMEOUT = 600
    JWKS_NEGATIVE_CACHE_TIMEOUT = 60
    uses_pkce = True

    def verify_launch_subject(self, profile: Profile, pending: PendingLaunch) -> LaunchSubjectCheck:
        """Verify Open edX OAuth identity against ``pending.lms_user_id`` when available.

        Args:
            profile: Sanitized user profile returned by Open edX OAuth2.
            pending: Pending LTI launch awaiting binding.

        Returns:
            ``"verified"`` when matched or when no Open edX username claim was sent;
            ``"mismatch"`` when ``pending.lms_user_id`` disagrees.
        """
        if pending.lms_user_id:
            if profile.external_user_id == pending.lms_user_id or (
                profile.username and profile.username.casefold() == pending.lms_user_id.casefold()
            ):
                return "verified"
            return "mismatch"
        return "verified"

    def __init__(self, provider: LoginProvider) -> None:
        """Initialize the adapter with a LoginProvider instance.

        Args:
            provider: Target LoginProvider configuration.
        """
        self.provider = provider
        self.base_url = provider.base_url.rstrip("/")

    @property
    def backend_base_url(self) -> str:
        """Return the base URL used for server-to-server HTTP requests."""
        if self.provider.internal_base_url:
            return self.provider.internal_base_url.rstrip("/")
        return self.base_url

    @property
    def authorize_endpoint(self) -> str:
        """Return the OAuth2 authorization URL."""
        return f"{self.base_url}/oauth2/authorize"

    @property
    def token_endpoint(self) -> str:
        """Return the OAuth2 token URL."""
        return f"{self.backend_base_url}/oauth2/access_token"

    @property
    def jwks_endpoint(self) -> str:
        """Return the platform JWKS URL.

        Open edX serves its signing keys at /auth/jwks.json on the LMS root; /oauth2/jwks.json
        is a 404 there.
        """
        return f"{self.backend_base_url}/auth/jwks.json"

    @property
    def user_api_endpoint(self) -> str:
        """Return the Open edX User API endpoint."""
        return f"{self.backend_base_url}/api/user/v1/me"

    def authorize_url(
        self, state: str, code_challenge: str, redirect_uri: str, nonce: str | None = None
    ) -> str:
        """Construct the authorization URL with PKCE S256 parameters.

        Args:
            state: Random cryptographic state parameter.
            code_challenge: PKCE SHA-256 challenge string.
            redirect_uri: Redirect URI registered with the LMS.
            nonce: Optional OIDC nonce (unused by Open edX OAuth).

        Returns:
            Fully formatted authorization URL.
        """
        session = OAuth2Session(
            client_id=self.provider.client_id,
            client_secret=self.provider.client_secret,
        )
        url, _ = session.create_authorization_url(
            self.authorize_endpoint,
            state=state,
            code_challenge=code_challenge,
            code_challenge_method="S256",
            scope="user_id profile email",
            redirect_uri=redirect_uri,
        )
        return url

    def exchange(
        self,
        code: str,
        code_verifier: str,
        redirect_uri: str,
        *,
        expected_nonce: str | None = None,
    ) -> Profile:
        """Exchange authorization code for user profile, discarding the raw access token.

        Args:
            code: Authorization code from provider redirect.
            code_verifier: Original PKCE code verifier.
            redirect_uri: Registered redirect URI used in authorize request.
            expected_nonce: Optional OIDC nonce, unused by Open edX OAuth.

        Returns:
            Normalized Profile data.

        Raises:
            OpenEdxOAuthError: If token request or profile extraction fails.
        """
        session = OAuth2Session(
            client_id=self.provider.client_id,
            client_secret=self.provider.client_secret,
        )
        # Without asymmetric_jwt (and unless the client is restricted) the LMS signs the JWT with an
        # HMAC secret that is not in the JWKS. Request RS512 only when a JWKS exists to verify it.
        asymmetric = {"asymmetric_jwt": "true"} if self._get_jwks() else {}
        try:
            token_data = session.fetch_token(
                self.token_endpoint,
                grant_type="authorization_code",
                code=code,
                redirect_uri=redirect_uri,
                code_verifier=code_verifier,
                token_type="jwt",
                timeout=10,
                **asymmetric,
            )
        except Exception as exc:
            logger.warning("Open edX token exchange failed: %s", exc)
            raise OpenEdxOAuthError(f"Failed to exchange authorization code: {exc}") from exc

        access_token = token_data.get("access_token")
        if not access_token:
            raise OpenEdxOAuthError("Token response did not contain an access_token.")

        # Attempt 1: Decode JWT access token via JWKS
        profile = self._decode_jwt_token(access_token)
        if profile is not None:
            return profile

        # Attempt 2: Fall back to Open edX User API endpoints
        logger.info("Falling back to Open edX User API profile retrieval")
        return self._fetch_user_api_profile(access_token, token_data.get("token_type", ""))

    def _cache_key(self) -> str:
        """Compute safe cache key for this provider's JWKS."""
        digest = hashlib.sha256(self.base_url.lower().encode()).hexdigest()
        return f"engage:jwks:{digest}"

    def _fetch_remote_jwks(self) -> dict[str, Any] | None:
        """Fetch remote JWKS key set and cache result (including negative caching).

        Returns:
            JWKS dictionary or None if unreachable.
        """
        cache_key = self._cache_key()
        try:
            resp = requests.get(self.jwks_endpoint, timeout=5)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and "keys" in data:
                    cache.set(cache_key, data, timeout=self.JWKS_CACHE_TIMEOUT)
                    return data
            logger.info(
                "JWKS endpoint returned status %s; negative caching for 60s", resp.status_code
            )
            cache.set(cache_key, {"keys": []}, timeout=self.JWKS_NEGATIVE_CACHE_TIMEOUT)
        except Exception as exc:
            logger.warning(
                "Failed to fetch JWKS from %s: %s; negative caching for 60s",
                self.jwks_endpoint,
                exc,
            )
            cache.set(cache_key, {"keys": []}, timeout=self.JWKS_NEGATIVE_CACHE_TIMEOUT)
        return None

    def _get_jwks(self) -> dict[str, Any] | None:
        """Fetch and cache JWKS key set for 10 minutes.

        Returns:
            JWKS dictionary or None if unreachable.
        """
        cached = cache.get(self._cache_key())
        if cached and isinstance(cached, dict):
            return cached if cached.get("keys") else None
        return self._fetch_remote_jwks()

    def _decode_jwt_token(self, token_str: str) -> Profile | None:
        """Decode and verify access token as a signed JWT against platform JWKS.

        Args:
            token_str: Raw JWT token string.

        Returns:
            Profile if valid JWT, None otherwise.
        """
        jwks_data = self._get_jwks()
        if not jwks_data:
            return None

        try:
            unverified_header = jwt.get_unverified_header(token_str)
            kid = unverified_header.get("kid")

            # Check if key is in cached JWKS; handle rotation by re-fetching if missing
            jwks_client = jwt.PyJWKSet.from_dict(jwks_data)
            signing_key = None
            for key in jwks_client.keys:
                if key.key_id == kid or not kid:
                    signing_key = key
                    break

            if not signing_key and kid:
                # Key rotation: re-fetch remote JWKS once
                fresh_jwks = self._fetch_remote_jwks()
                if fresh_jwks:
                    jwks_client = jwt.PyJWKSet.from_dict(fresh_jwks)
                    for key in jwks_client.keys:
                        if key.key_id == kid:
                            signing_key = key
                            break

            if not signing_key:
                logger.warning("No matching signing key found in JWKS for kid=%s", kid)
                return None

            expected_issuer = f"{self.base_url}/oauth2"
            # Whitelist strictly asymmetric algorithms (prevent algorithm confusion attacks).
            # RS512 is the LMS default (JWT_SIGNING_ALGORITHM).
            # aud is the platform-wide JWT_AUDIENCE (e.g. "openedx"), not this client's id, so it
            # cannot be checked here; the issuer, signature and exp checks carry the trust.
            claims = jwt.decode(
                token_str,
                signing_key.key,
                algorithms=["RS256", "RS512", "ES256"],
                issuer=expected_issuer,
                options={"verify_aud": False, "require": ["exp"]},
            )

            external_user_id = str(claims.get("user_id", "")).strip()
            if not external_user_id:
                return None

            username = claims.get("preferred_username") or claims.get("username") or ""
            email = claims.get("email") or None
            name = claims.get("name") or username

            return Profile(
                external_user_id=external_user_id,
                username=username,
                email=email,
                name=name,
            )
        except Exception as exc:
            logger.info("JWT verification failed, falling back to API: %s", exc)
            return None

    def _get_user_api_json(self, url: str, headers: dict[str, str]) -> dict[str, Any]:
        """GET a User API endpoint and return its JSON object.

        Args:
            url: Absolute User API URL.
            headers: Request headers, including the Authorization header.

        Returns:
            Decoded JSON object.

        Raises:
            OpenEdxOAuthError: If the response status is not 200.
        """
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code != 200:
            detail = resp.text[:200].strip() if resp.text else "No response body"
            raise OpenEdxOAuthError(f"User API returned status {resp.status_code}: {detail}")
        data: dict[str, Any] = resp.json()
        return data

    def _fetch_user_api_profile(self, access_token: str, token_type: str) -> Profile:
        """Fetch profile from Open edX REST User API.

        /api/user/v1/me returns only {"username": ...}. The numeric id, email and name come from
        /api/user/v1/accounts/{username}, which is accepted only if it names the same user.

        Args:
            access_token: Access token issued by the token endpoint.
            token_type: token_type from the token response ("JWT" or "Bearer").

        Returns:
            Profile with resolved user attributes.

        Raises:
            OpenEdxOAuthError: If a User API request fails or the account does not match.
        """
        # The LMS accepts JWT access tokens only under the "JWT" scheme; "Bearer" is for opaque
        # tokens.
        scheme = "JWT" if token_type.upper() == "JWT" else "Bearer"
        headers = {"Authorization": f"{scheme} {access_token}"}
        try:
            me = self._get_user_api_json(self.user_api_endpoint, headers)
            username = str(me.get("username") or "")
            if not username:
                raise OpenEdxOAuthError("User API /me response missing username.")

            account_url = f"{self.backend_base_url}/api/user/v1/accounts/{quote(username, safe='')}"
            account = self._get_user_api_json(account_url, headers)
            if account.get("username") != username:
                raise OpenEdxOAuthError("Account API returned a different username than /me.")

            external_user_id = str(account.get("id") or "").strip()
            if not external_user_id:
                raise OpenEdxOAuthError("Account API response missing id.")

            return Profile(
                external_user_id=external_user_id,
                username=username,
                email=account.get("email") or None,
                name=account.get("name") or username,
            )
        except OpenEdxOAuthError:
            raise
        except Exception as exc:
            raise OpenEdxOAuthError(f"Failed to fetch user profile from API: {exc}") from exc
