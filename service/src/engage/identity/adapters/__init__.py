"""Identity provider adapter registry and factory."""

from __future__ import annotations

from typing import TYPE_CHECKING

from engage.identity.models import LoginProvider

from .base import LaunchSubjectCheck, OAuthAdapter, OAuthExchangeError, Profile
from .canvas import CanvasOAuthAdapter, CanvasOAuthError
from .moodle import MoodleOAuthAdapter, MoodleOAuthError
from .moodle_core import MoodleCoreOAuthAdapter, MoodleCoreOAuthError
from .oidc import OidcIdentityAdapter, OidcIdentityError
from .openedx import OpenEdxOAuthAdapter, OpenEdxOAuthError

if TYPE_CHECKING:
    from engage.lti.models import PendingLaunch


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
    if provider.kind == "moodle_core":
        return MoodleCoreOAuthAdapter(provider)
    if provider.kind == "canvas":
        return CanvasOAuthAdapter(provider)
    if provider.kind == "oidc":
        return OidcIdentityAdapter(provider)
    if provider.kind == "saml":
        raise NotImplementedError("SAML authentication does not use OAuthAdapter.")
    raise ValueError(f"Unsupported login provider kind: {provider.kind}")


def sign_in_is_guarded(provider: LoginProvider) -> bool:
    """Say whether the server's own requests during a sign-in go through the outbound guard.

    A diagnostic asks this, so that it never calls a sign-in broken that works.

    Args:
        provider: A provider of any kind but SAML, whose sign-in sends no request.

    Returns:
        False when the adapter reaches private and plain http addresses, and uses the proxy of the
        environment.

    Raises:
        ValueError: If provider kind is unsupported.
    """
    return bool(getattr(get_adapter(provider), "_use_guard", True))


def verify_launch_subject(
    provider: LoginProvider, profile: Profile, pending: PendingLaunch
) -> LaunchSubjectCheck:
    """Verify whether an authenticated provider profile matches the pending LTI launch user.

    Args:
        provider: LoginProvider that verified the user.
        profile: Sanitized user profile returned by the provider.
        pending: Pending LTI launch awaiting identity binding.

    Returns:
        ``"verified"``, ``"mismatch"``, or ``"confirm_required"``.
    """
    if provider.kind == "saml":
        return "confirm_required"
    return get_adapter(provider).verify_launch_subject(profile, pending)


__all__ = [
    "CanvasOAuthAdapter",
    "CanvasOAuthError",
    "LaunchSubjectCheck",
    "MoodleCoreOAuthAdapter",
    "MoodleCoreOAuthError",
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
    "sign_in_is_guarded",
    "verify_launch_subject",
]
