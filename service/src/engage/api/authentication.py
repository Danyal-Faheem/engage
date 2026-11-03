"""Token authentication for the framed LTI Deep Linking picker (stage 7.6)."""

from __future__ import annotations

from typing import Any

from drf_spectacular.extensions import OpenApiAuthenticationExtension
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.request import Request

from engage.lti.models import DeepLinkSession
from engage.lti.services import _digest

DEEP_LINK_TOKEN_HEADER = "X-Engage-Deep-Link"
DEEP_LINK_TOKEN_META = "HTTP_X_ENGAGE_DEEP_LINK"
MAX_TOKEN_LENGTH = 128


class DeepLinkPrincipal:
    """Stand-in request user for a framed picker whose LTI subject has no Engage user yet.

    It carries no identity and no permissions beyond passing ``IsAuthenticated`` on the
    deep-link endpoints, which only authenticate with this class.
    """

    is_authenticated = True
    is_anonymous = False
    is_active = True
    is_staff = False
    is_superuser = False
    pk = None
    id = None


class DeepLinkTokenAuthentication(BaseAuthentication):
    """Authenticate a request by the ``X-Engage-Deep-Link`` header of a framed session.

    The authenticator is attached only to ``DeepLinkViewSet``, so the header gives no access to
    any other API. A request without the header falls through to session authentication. A
    present but unknown, expired or consumed token fails with 401, which also makes a replayed
    token useless once the selection has been submitted.
    """

    def authenticate(self, request: Request) -> tuple[Any, DeepLinkSession] | None:
        """Resolve the framed session for the request, if the header is present.

        Args:
            request: The incoming DRF request.

        Returns:
            ``(user, session)`` where ``user`` is the linked Engage user or a
            ``DeepLinkPrincipal``, or None when the header is absent.

        Raises:
            AuthenticationFailed: If the token is malformed, unknown, expired or used.
        """
        token = request.META.get(DEEP_LINK_TOKEN_META, "")
        if not token:
            return None
        if len(token) > MAX_TOKEN_LENGTH:
            raise AuthenticationFailed("Invalid deep link token.")
        session = (
            DeepLinkSession.objects.select_related("user", "registration", "deployment", "context")
            .filter(token_hash=_digest(token), framed=True)
            .first()
        )
        if (
            session is None
            or not session.is_valid
            or not session.registration.enabled
            or (session.user is not None and not session.user.is_active)
        ):
            raise AuthenticationFailed("Invalid deep link token.")
        return (session.user if session.user is not None else DeepLinkPrincipal(), session)

    def authenticate_header(self, request: Request) -> str | None:
        """Return the ``WWW-Authenticate`` value for requests that sent a token.

        A bad token answers 401. A request without the header gets no challenge, so DRF falls
        back to the 403 that session authentication produces for anonymous callers.

        Args:
            request: The incoming DRF request.

        Returns:
            The challenge string, or None when the header is absent.
        """
        if request.META.get(DEEP_LINK_TOKEN_META):
            return "DeepLinkToken"
        return None


class DeepLinkTokenAuthenticationScheme(OpenApiAuthenticationExtension):
    """Describe the deep link token header in the OpenAPI schema."""

    target_class = "engage.api.authentication.DeepLinkTokenAuthentication"
    name = "deepLinkToken"

    def get_security_definition(self, auto_schema: Any) -> dict[str, str]:  # noqa: ANN401
        """Return the OpenAPI security scheme for the header.

        Args:
            auto_schema: The schema generator context.

        Returns:
            An ``apiKey`` scheme in the request header.
        """
        return {"type": "apiKey", "in": "header", "name": DEEP_LINK_TOKEN_HEADER}
