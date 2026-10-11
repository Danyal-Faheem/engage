"""LTI JWT generation and Bearer token authentication."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from django.conf import settings
from django.utils import timezone as dj_timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed

from engage.accounts.models import User
from engage.lti.models import LaunchGrant


def generate_lti_jwt(
    user_id: Any,
    launch_grant_id: Any,
    context_id: Any = None,
    expires_in_seconds: int = 8 * 3600,
) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "launch_grant_id": str(launch_grant_id),
        "context_id": str(context_id) if context_id else None,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=expires_in_seconds)).timestamp()),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm="HS256")


class LTIBearerAuthentication(BaseAuthentication):
    """Authenticate requests presenting a signed Bearer token issued during LTI launch."""

    def authenticate(self, request: Any) -> tuple[User, str] | None:
        auth_header = request.headers.get("Authorization", "")
        if not auth_header:
            return None

        parts = auth_header.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return None

        raw_token = parts[1]
        try:
            payload = jwt.decode(raw_token, settings.SECRET_KEY, algorithms=["HS256"])
        except jwt.PyJWTError as exc:
            raise AuthenticationFailed(f"Invalid token: {exc}") from exc

        user_id = payload.get("sub")
        grant_id = payload.get("launch_grant_id")
        if not user_id or not grant_id:
            raise AuthenticationFailed("Token missing required user or launch grant claims.")

        try:
            user = User.objects.get(pk=user_id)
        except (User.DoesNotExist, ValueError):
            raise AuthenticationFailed("User not found.")

        if not user.is_active:
            raise AuthenticationFailed("User account is inactive.")

        try:
            grant = LaunchGrant.objects.select_related("registration", "context").get(pk=grant_id)
        except (LaunchGrant.DoesNotExist, ValueError):
            raise AuthenticationFailed("Launch grant not found.")

        now = dj_timezone.now()
        if grant.revoked_at is not None or grant.expires_at <= now:
            raise AuthenticationFailed("Launch grant is expired or revoked.")
        if not grant.registration.enabled:
            raise AuthenticationFailed("LTI registration is disabled.")

        request.launch_grant = grant
        request.launch_context = grant.context

        return (user, raw_token)

    def authenticate_header(self, request: Any) -> str:
        return 'Bearer realm="api"'


class LTIBearerTokenScheme:
    """Swagger OpenAPI security scheme extension for LTIBearerAuthentication."""


try:
    from drf_spectacular.extensions import OpenApiAuthenticationExtension

    class OpenApiLTIBearerTokenScheme(OpenApiAuthenticationExtension):
        target_class = "engage.lti.auth.LTIBearerAuthentication"
        name = "LTIBearerAuth"

        def get_security_definition(self, auto_schema: Any) -> dict[str, Any]:
            return {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "JWT",
            }

except ImportError:
    pass
