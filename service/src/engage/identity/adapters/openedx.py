"""Open edX OAuth2 client adapter implementing authorization and token exchange."""

from __future__ import annotations

import hashlib
import logging
from typing import Any

import jwt
import requests
from authlib.integrations.requests_client import OAuth2Session
from django.core.cache import cache

from engage.identity.models import LoginProvider

from .base import Profile

logger = logging.getLogger(__name__)


class OpenEdxOAuthError(Exception):
    """Exception raised when Open edX OAuth2 exchange or verification fails."""


class OpenEdxOAuthAdapter:
    """OAuth2 adapter for Open edX platforms supporting PKCE, JWKS, and API fallback.

    This adapter performs authorization code exchange with an Open edX LMS. It attempts
    to decode and verify the JWT access token against the platform JWKS endpoint
    ({base_url}/oauth2/jwks.json) with a 10-minute cache and 60-second negative cache.
    If JWT verification is unavailable or the platform returns an opaque token, it falls
    back to GET {base_url}/api/user/v1/me.
    """

    JWKS_CACHE_TIMEOUT = 600
    JWKS_NEGATIVE_CACHE_TIMEOUT = 60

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
        """Return the platform JWKS URL."""
        return f"{self.backend_base_url}/oauth2/jwks.json"

    @property
    def user_api_endpoint(self) -> str:
        """Return the Open edX User API endpoint."""
        return f"{self.backend_base_url}/api/user/v1/me"

    def authorize_url(self, state: str, code_challenge: str, redirect_uri: str) -> str:
        """Construct the authorization URL with PKCE S256 parameters.

        Args:
            state: Random cryptographic state parameter.
            code_challenge: PKCE SHA-256 challenge string.
            redirect_uri: Redirect URI registered with the LMS.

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

    def exchange(self, code: str, code_verifier: str, redirect_uri: str) -> Profile:
        """Exchange authorization code for user profile, discarding the raw access token.

        Args:
            code: Authorization code from provider redirect.
            code_verifier: Original PKCE code verifier.
            redirect_uri: Registered redirect URI used in authorize request.

        Returns:
            Normalized Profile data.

        Raises:
            OpenEdxOAuthError: If token request or profile extraction fails.
        """
        session = OAuth2Session(
            client_id=self.provider.client_id,
            client_secret=self.provider.client_secret,
        )
        try:
            token_data = session.fetch_token(
                self.token_endpoint,
                grant_type="authorization_code",
                code=code,
                redirect_uri=redirect_uri,
                code_verifier=code_verifier,
                timeout=10,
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

        # Attempt 2: Fall back to Open edX User API endpoint
        logger.info("Falling back to Open edX /api/user/v1/me profile retrieval")
        return self._fetch_user_api_profile(access_token)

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
            # Whitelist strictly asymmetric algorithms (prevent algorithm confusion attacks)
            claims = jwt.decode(
                token_str,
                signing_key.key,
                algorithms=["RS256", "ES256"],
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

    def _fetch_user_api_profile(self, access_token: str) -> Profile:
        """Fetch profile from Open edX REST User API.

        Args:
            access_token: Bearer access token string.

        Returns:
            Profile with resolved user attributes.

        Raises:
            OpenEdxOAuthError: If user API request fails.
        """
        me_url = self.user_api_endpoint
        try:
            resp = requests.get(
                me_url,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=10,
            )
            if resp.status_code != 200:
                detail = resp.text[:200].strip() if resp.text else "No response body"
                raise OpenEdxOAuthError(f"User API returned status {resp.status_code}: {detail}")
            data = resp.json()
            external_user_id = str(data.get("id") or data.get("user_id") or "").strip()
            if not external_user_id:
                raise OpenEdxOAuthError("User API response missing id/user_id.")

            username = data.get("username", "")
            email = data.get("email") or None
            name = data.get("name") or username

            return Profile(
                external_user_id=external_user_id,
                username=username,
                email=email,
                name=name,
            )
        except OpenEdxOAuthError:
            raise
        except Exception as exc:
            raise OpenEdxOAuthError(f"Failed to fetch user profile from API: {exc}") from exc
