"""LTI JWT generation and Bearer token authentication."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from django.conf import settings
from django.http import HttpRequest
from django.utils import timezone as dj_timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed

from engage.accounts.models import User
from engage.lti.models import LaunchGrant


def get_jwt_signing_key() -> bytes:
    """Compute the HMAC signing key used for LTI JWT bearer tokens.

    Returns:
        A SHA-256 byte digest for HMAC signing.
    """
    secret = getattr(settings, "LTI_JWT_SECRET", None) or settings.SECRET_KEY
    return hashlib.sha256(f"engage.lti.jwt.signing:{secret}".encode()).digest()


def generate_lti_jwt(
    user_id: uuid.UUID | str,
    launch_grant_id: uuid.UUID | str,
    context_id: uuid.UUID | str | None = None,
    expires_in_seconds: int = 8 * 3600,
) -> str:
    """Generate a signed LTI JWT bearer token for API access.

    Args:
        user_id: Primary key of the authenticated user.
        launch_grant_id: Primary key of the associated LaunchGrant.
        context_id: Optional primary key of the associated LTIContext.
        expires_in_seconds: Token validity duration in seconds (defaults to 8 hours).

    Returns:
        Encoded HS256 JWT string.
    """
    now = datetime.now(UTC)
    payload = {
        "iss": "engage",
        "aud": "engage-api",
        "sub": str(user_id),
        "launch_grant_id": str(launch_grant_id),
        "context_id": str(context_id) if context_id else None,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=expires_in_seconds)).timestamp()),
    }
    return jwt.encode(payload, get_jwt_signing_key(), algorithm="HS256")


def decode_lti_jwt(raw_token: str) -> dict[str, Any]:
    """Decode and validate an LTI JWT bearer token.

    Args:
        raw_token: Raw encoded JWT string.

    Returns:
        Dictionary of decoded claims.

    Raises:
        jwt.PyJWTError: If signature, issuer, or audience validation fails.
    """
    return jwt.decode(
        raw_token,
        get_jwt_signing_key(),
        algorithms=["HS256"],
        issuer="engage",
        audience="engage-api",
    )


class LTIBearerAuthentication(BaseAuthentication):
    """Authenticate requests presenting a signed Bearer token issued during LTI launch."""

    def authenticate(self, request: HttpRequest) -> tuple[User, str] | None:
        """Authenticate request using Authorization header Bearer token.

        Args:
            request: The incoming request.

        Returns:
            Tuple of (User, raw_token) on success, or None if no token present.

        Raises:
            AuthenticationFailed: If the token is invalid, expired, revoked, or user not found.
        """
        auth_header = request.headers.get("Authorization", "")
        if not auth_header:
            return None

        parts = auth_header.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return None

        raw_token = parts[1]
        try:
            payload = decode_lti_jwt(raw_token)
        except jwt.PyJWTError as exc:
            raise AuthenticationFailed(f"Invalid token: {exc}") from exc

        user_id = payload.get("sub")
        grant_id = payload.get("launch_grant_id")
        if not user_id or not grant_id:
            raise AuthenticationFailed("Token missing required user or launch grant claims.")

        try:
            user = User.objects.get(pk=user_id)
        except (User.DoesNotExist, ValueError):
            raise AuthenticationFailed("User not found.") from None

        if not user.is_active:
            raise AuthenticationFailed("User account is inactive.")

        try:
            grant = LaunchGrant.objects.select_related("registration", "context").get(pk=grant_id)
        except (LaunchGrant.DoesNotExist, ValueError):
            raise AuthenticationFailed("Launch grant not found.") from None

        if grant.user_id != user.pk:
            raise AuthenticationFailed("Launch grant user mismatch.")

        now = dj_timezone.now()
        if grant.revoked_at is not None or grant.expires_at <= now:
            raise AuthenticationFailed("Launch grant is expired or revoked.")
        if not grant.registration.enabled:
            raise AuthenticationFailed("LTI registration is disabled.")

        request.launch_grant = grant  # type: ignore[attr-defined]
        request.launch_context = grant.context  # type: ignore[attr-defined]
        request.lti_context = grant.context  # type: ignore[attr-defined]

        return (user, raw_token)

    def authenticate_header(self, request: HttpRequest) -> str:
        """Return the WWW-Authenticate header value for 401 challenges.

        Args:
            request: The incoming request.

        Returns:
            String header value for Bearer realm.
        """
        return 'Bearer realm="api"'


class LTIBearerTokenScheme:
    """Swagger OpenAPI security scheme extension for LTIBearerAuthentication."""


try:
    from drf_spectacular.extensions import OpenApiAuthenticationExtension

    class OpenApiLTIBearerTokenScheme(OpenApiAuthenticationExtension):
        """OpenAPI authentication extension documenting LTIBearerAuthentication."""

        target_class = "engage.lti.auth.LTIBearerAuthentication"
        name = "LTIBearerAuth"

        def get_security_definition(self, auto_schema: Any) -> dict[str, Any]:
            """Return OpenAPI security scheme dictionary.

            Args:
                auto_schema: AutoSchema generator instance.

            Returns:
                Dictionary defining HTTP bearer scheme with JWT format.
            """
            return {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "JWT",
            }

except ImportError:
    pass
