"""Identity provider adapter registry and factory."""

from __future__ import annotations

from engage.identity.models import LoginProvider

from .base import OAuthAdapter, OAuthExchangeError, Profile
from .canvas import CanvasOAuthAdapter, CanvasOAuthError
from .moodle import MoodleOAuthAdapter, MoodleOAuthError
from .oidc import OidcIdentityAdapter, OidcIdentityError
from .openedx import OpenEdxOAuthAdapter, OpenEdxOAuthError


def get_adapter(provider: LoginProvider) -> OAuthAdapter:
    """Return the configured OAuthAdapter instance for a LoginProvider.

    Args:
        provider: Target LoginProvider configuration.

    Returns:
        OAuthAdapter instance.

    Raises:
        NotImplementedError: If provider kind is ``saml`` (handled outside OAuthAdapter).
        ValueError: If provider kind is unsupported.
    """
    if provider.kind == "openedx":
        return OpenEdxOAuthAdapter(provider)
    if provider.kind == "moodle":
        return MoodleOAuthAdapter(provider)
    if provider.kind == "canvas":
        return CanvasOAuthAdapter(provider)
    if provider.kind == "oidc":
        return OidcIdentityAdapter(provider)
    if provider.kind == "saml":
        raise NotImplementedError("SAML authentication does not use OAuthAdapter.")
    raise ValueError(f"Unsupported login provider kind: {provider.kind}")


__all__ = [
    "CanvasOAuthAdapter",
    "CanvasOAuthError",
    "MoodleOAuthAdapter",
    "MoodleOAuthError",
    "OAuthAdapter",
    "OAuthExchangeError",
    "OidcIdentityAdapter",
    "OidcIdentityError",
    "OpenEdxOAuthAdapter",
    "OpenEdxOAuthError",
    "Profile",
    "get_adapter",
]
