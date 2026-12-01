"""Token authentication for the framed LTI Deep Linking picker (stage 7.6)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

from django.contrib.auth.models import AnonymousUser
from drf_spectacular.extensions import OpenApiAuthenticationExtension
from rest_framework import viewsets
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.throttling import BaseThrottle

from engage.integrations.models import ApiToken
from engage.integrations.services import (
    API_TOKEN_PREFIX,
    MAX_API_TOKEN_LENGTH,
    find_api_token,
    record_api_token_use,
)
from engage.lti.models import DeepLinkSession
from engage.lti.services import _digest

from .throttling import ApiTokenThrottle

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


def _bearer_token(request: Request) -> str:
    """Return the ``eng_`` token from an ``Authorization: Bearer`` header, or an empty string.

    Args:
        request: The incoming DRF request.

    Returns:
        The raw token value, or "" when the header is absent or is not an Engage token.
    """
    scheme, _, value = str(request.META.get("HTTP_AUTHORIZATION", "")).strip().partition(" ")
    value = value.strip()
    if scheme.lower() != "bearer" or not value.startswith(API_TOKEN_PREFIX):
        return ""
    return value


class ApiTokenAuthentication(BaseAuthentication):
    """Authenticate a public API request by its ``Authorization: Bearer eng_...`` token.

    Only the viewsets that serve token reads list this class, so a token has no effect anywhere
    else. A valid token acts as an anonymous visitor, so the views show exactly what the public
    sees, and ``request.auth`` holds the ApiToken. A missing, revoked, expired or unknown token
    fails with 401.
    """

    def authenticate(self, request: Request) -> tuple[AnonymousUser, ApiToken] | None:
        """Resolve the token in the request, if one is present.

        Args:
            request: The incoming DRF request.

        Returns:
            ``(AnonymousUser(), token)``, or None when the header carries no Engage token.

        Raises:
            AuthenticationFailed: If the token is too long, unknown, revoked or expired.
        """
        raw_token = _bearer_token(request)
        if not raw_token:
            return None
        if len(raw_token) > MAX_API_TOKEN_LENGTH:
            raise AuthenticationFailed("Invalid API token.")
        token = find_api_token(raw_token)
        if token is None:
            raise AuthenticationFailed("Invalid API token.")
        record_api_token_use(token)
        return (AnonymousUser(), token)

    def authenticate_header(self, request: Request) -> str | None:
        """Return the challenge for requests that presented an Engage token.

        Args:
            request: The incoming DRF request.

        Returns:
            ``"Bearer"`` when the request carried an Engage token, otherwise None, so an
            anonymous request keeps the 403 it gets from session authentication.
        """
        return "Bearer" if _bearer_token(request) else None


class ApiTokenScopePermission(BasePermission):
    """Admit a token request only for a read action whose scope the token holds.

    A viewset maps each action a token may call to its scope in ``api_token_scopes``. An action
    the mapping does not name refuses every token, so a write, a roster or a calendar feed cannot
    be reached with one.
    """

    def has_permission(self, request: Request, view: object) -> bool:
        """Check the method, the action and the token's scopes.

        Args:
            request: The DRF request.
            view: The viewset handling the request.

        Returns:
            True only for a GET or HEAD on a mapped action whose scope the token carries.
        """
        token = request.auth
        if not isinstance(token, ApiToken) or request.method not in ("GET", "HEAD"):
            return False
        mapping: Mapping[str, str] = getattr(view, "api_token_scopes", {})
        required = mapping.get(str(getattr(view, "action", "")))
        return required is not None and token.has_scope(required)


class ApiTokenReadMixin(viewsets.GenericViewSet):
    """Let a viewset's mapped read actions serve API tokens; session requests are unchanged.

    A token request gets ``ApiTokenScopePermission`` and the per-token throttle in place of the
    session permissions and throttles.
    """

    api_token_scopes: ClassVar[Mapping[str, str]] = {}

    def is_token_request(self) -> bool:
        """Say whether this request authenticated with a public API token.

        Returns:
            True for a token request. Views use it to serve the public fields only.
        """
        return isinstance(getattr(getattr(self, "request", None), "auth", None), ApiToken)

    def get_permissions(self) -> Sequence[Any]:
        """Return the scope check for token requests, otherwise the viewset's permissions.

        Returns:
            The permission list for this request.
        """
        if isinstance(getattr(self.request, "auth", None), ApiToken):
            return [ApiTokenScopePermission()]
        return super().get_permissions()

    def get_throttles(self) -> list[BaseThrottle]:
        """Return the per-token throttle for token requests, otherwise the usual throttles.

        Returns:
            The throttle list for this request.
        """
        if isinstance(getattr(self.request, "auth", None), ApiToken):
            return [ApiTokenThrottle()]
        return super().get_throttles()


class ApiTokenAuthenticationScheme(OpenApiAuthenticationExtension):
    """Describe the public API bearer token in the OpenAPI schema."""

    target_class = "engage.api.authentication.ApiTokenAuthentication"
    name = "apiToken"

    def get_security_definition(self, auto_schema: Any) -> dict[str, str]:  # noqa: ANN401
        """Return the OpenAPI security scheme for the bearer token.

        Args:
            auto_schema: The schema generator context.

        Returns:
            An HTTP bearer scheme.
        """
        return {"type": "http", "scheme": "bearer", "bearerFormat": "eng_<token>"}
