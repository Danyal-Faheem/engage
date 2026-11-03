"""Base interfaces and data structures for external OAuth2 providers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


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

    def authorize_url(self, state: str, code_challenge: str, redirect_uri: str) -> str:
        """Construct the authorization redirect URL.

        Args:
            state: Cryptographic state parameter.
            code_challenge: PKCE S256 code challenge.
            redirect_uri: Registered callback URL.

        Returns:
            Fully-qualified authorization URL.
        """
        ...

    def exchange(self, code: str, code_verifier: str, redirect_uri: str) -> Profile:
        """Exchange an authorization code for user profile data.

        Args:
            code: The authorization code from the callback.
            code_verifier: The PKCE code verifier matching the original challenge.
            redirect_uri: The callback URL used in the authorize request.

        Returns:
            Resolved user Profile.

        Raises:
            IdentityError: If token exchange or profile extraction fails.
        """
        ...
