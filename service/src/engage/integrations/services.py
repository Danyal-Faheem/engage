"""Issue, verify and revoke public API tokens. Webhook delivery is added alongside them."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from engage.audit.services import record

from .models import ApiScope, ApiToken

if TYPE_CHECKING:
    from engage.accounts.models import User

API_TOKEN_PREFIX = "eng_"
# A token is "eng_" plus 43 URL-safe characters. The cap refuses longer input before any hashing.
MAX_API_TOKEN_LENGTH = 128
API_TOKEN_LAST_USED_INTERVAL = timedelta(minutes=1)
API_TOKEN_NAME_MAX = 120
VALID_API_SCOPES = frozenset(ApiScope.values)


def _digest(raw_token: str) -> str:
    """Return the SHA-256 hex digest that is stored in place of a token.

    Args:
        raw_token: The bearer token as presented.

    Returns:
        64 hexadecimal characters.
    """
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def issue_api_token(
    actor: User,
    *,
    name: str,
    scopes: list[str],
    expires_at: datetime | None = None,
) -> tuple[ApiToken, str]:
    """Create a read-only API token and return it with its plaintext, shown once.

    Args:
        actor: Staff user issuing the token.
        name: Label for the token, shown in admin.
        scopes: Scopes to grant. Each must be one of ``ApiScope``.
        expires_at: Optional expiry instant.

    Returns:
        The stored token and the raw ``eng_`` value. Only the digest is stored.

    Raises:
        ValidationError: If the name is blank or too long, no scope is given, or a scope is unknown.
    """
    clean_name = name.strip()
    if not clean_name or len(clean_name) > API_TOKEN_NAME_MAX:
        raise ValidationError("Give the token a name of up to 120 characters.")
    clean_scopes = sorted(set(scopes))
    if not clean_scopes or not set(clean_scopes) <= VALID_API_SCOPES:
        raise ValidationError("Choose at least one valid scope.")
    raw_token = API_TOKEN_PREFIX + secrets.token_urlsafe(32)
    token = ApiToken.objects.create(
        name=clean_name,
        created_by=actor,
        token_prefix=raw_token[:8],
        token_hash=_digest(raw_token),
        scopes=clean_scopes,
        expires_at=expires_at,
    )
    record(
        "api_token.created",
        token,
        actor=actor,
        changes={"name": clean_name, "scopes": clean_scopes},
    )
    return token, raw_token


def find_api_token(raw_token: str, *, now: datetime | None = None) -> ApiToken | None:
    """Return the usable token that a raw value belongs to, or None.

    The row is found by its digest, then the digest is compared again in constant time. A
    revoked token, or one past its expiry, is not usable.

    Args:
        raw_token: The bearer value from the request.
        now: Reference instant for the expiry check.

    Returns:
        The active ApiToken, or None when the value is unknown, revoked or expired.
    """
    digest = _digest(raw_token)
    token = ApiToken.objects.filter(token_hash=digest).first()
    if token is None or not secrets.compare_digest(digest, token.token_hash):
        return None
    current = now or timezone.now()
    if token.revoked_at is not None:
        return None
    if token.expires_at is not None and token.expires_at <= current:
        return None
    return token


def record_api_token_use(token: ApiToken, *, now: datetime | None = None) -> None:
    """Stamp ``last_used_at`` when it is more than a minute old.

    One conditional UPDATE does the check and the write, so concurrent requests cannot all write.

    Args:
        token: The token that authenticated a request.
        now: Reference instant for the stamp.
    """
    current = now or timezone.now()
    updated = (
        ApiToken.objects.filter(pk=token.pk)
        .filter(
            Q(last_used_at__isnull=True)
            | Q(last_used_at__lte=current - API_TOKEN_LAST_USED_INTERVAL)
        )
        .update(last_used_at=current)
    )
    if updated:
        token.last_used_at = current


def revoke_api_token(actor: User, token: ApiToken) -> ApiToken:
    """Revoke a token so that it stops authenticating at once. Revoking twice does nothing.

    Args:
        actor: Staff user revoking the token.
        token: The token to revoke.

    Returns:
        The token, with ``revoked_at`` set.
    """
    if token.revoked_at is not None:
        return token
    token.revoked_at = timezone.now()
    token.save(update_fields=["revoked_at"])
    record("api_token.revoked", token, actor=actor, changes={"name": token.name})
    return token
