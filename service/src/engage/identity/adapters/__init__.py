"""Identity provider adapter registry and factory."""

from __future__ import annotations

from engage.identity.models import LoginProvider

from .base import OAuthAdapter, OAuthExchangeError, Profile
from .moodle import MoodleOAuthAdapter, MoodleOAuthError
from .openedx import OpenEdxOAuthAdapter, OpenEdxOAuthError


def get_adapter(provider: LoginProvider) -> OAuthAdapter:
    """Return the configured OAuthAdapter instance for a LoginProvider.

    Args:
        provider: Target LoginProvider configuration.

    Returns:
        OAuthAdapter instance.

    Raises:
        ValueError: If provider kind is unsupported.
    """
    if provider.kind == "openedx":
        return OpenEdxOAuthAdapter(provider)
    if provider.kind == "moodle":
        return MoodleOAuthAdapter(provider)
    raise ValueError(f"Unsupported login provider kind: {provider.kind}")


__all__ = [
    "MoodleOAuthAdapter",
    "MoodleOAuthError",
    "OAuthAdapter",
    "OAuthExchangeError",
    "OpenEdxOAuthAdapter",
    "OpenEdxOAuthError",
    "Profile",
    "get_adapter",
]
