"""Base interfaces and data structures for external OAuth2 providers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from engage.lti.models import PendingLaunch

LaunchSubjectCheck = Literal["verified", "mismatch", "confirm_required"]


@dataclass(frozen=True)
class Profile:
    """Standardized user profile attributes returned by an OAuth provider."""

    external_user_id: str
    username: str
    email: str | None
    name: str


class OAuthExchangeError(Exception):
    """Raised by any adapter when a token exchange or profile verification fails."""


class OAuthAdapter(Protocol):
    """Protocol for external identity provider adapters."""

    uses_pkce: bool

    def authorize_url(
        self, state: str, code_challenge: str, redirect_uri: str, nonce: str | None = None
    ) -> str:
        """Construct the authorization redirect URL.

        Args:
            state: Cryptographic state parameter.
            code_challenge: PKCE S256 code challenge.
            redirect_uri: Registered callback URL.
            nonce: Optional OIDC nonce to bind to the authorization response.

        Returns:
            Fully-qualified authorization URL.
        """
        ...

    def exchange(
        self,
        code: str,
        code_verifier: str,
        redirect_uri: str,
        *,
        expected_nonce: str | None = None,
    ) -> Profile:
        """Exchange an authorization code for user profile data.

        Args:
            code: The authorization code from the callback.
            code_verifier: The PKCE code verifier matching the original challenge.
            redirect_uri: The callback URL used in the authorize request.
            expected_nonce: Optional OIDC nonce to verify against the returned token.

        Returns:
            Resolved user Profile.

        Raises:
            IdentityError: If token exchange or profile extraction fails.
        """
        ...

    def verify_launch_subject(self, profile: Profile, pending: PendingLaunch) -> LaunchSubjectCheck:
        """Verify whether an authenticated profile matches the launching LMS user.

        Args:
            profile: Sanitized user profile returned by this adapter.
            pending: Pending LTI launch awaiting identity completion.

        Returns:
            ``"verified"``, ``"mismatch"``, or ``"confirm_required"``.
        """
        ...
