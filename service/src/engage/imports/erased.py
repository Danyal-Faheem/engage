"""The list that keeps an erased person from coming back with the next import file.

It holds a keyed hash of each sign-in identity of an erased account, never the identity itself. A
person on the list can still sign in, and has an account again from then on.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable
from uuid import UUID

from django.conf import settings

from engage.lti.provider_sites import normalized_site

from .models import ErasedImportKey

_PURPOSE = "engage.erased-import"


class ErasedPersonError(Exception):
    """Raised when an import would make an account for someone who was erased."""


def provider_key(provider_id: UUID, subject: str) -> str:
    """Return the key of a sign-in through a login provider.

    Args:
        provider_id: The login provider.
        subject: The identifier it sends for the person.

    Returns:
        Hex-encoded HMAC-SHA256 digest.
    """
    return _key("provider", str(provider_id), subject)


def lti_key(issuer: str, subject: str) -> str:
    """Return the key of a sign-in from an LTI platform.

    It names the platform and not its registration, because a platform that is registered again
    keeps its people.

    Args:
        issuer: The issuer of the platform.
        subject: The identifier it sends for the person.

    Returns:
        Hex-encoded HMAC-SHA256 digest.
    """
    return _key("lti", normalized_site(issuer), subject)


def _key(kind: str, source: str, subject: str) -> str:
    """Hash one identity with the installation's secret. No part before the last has a newline."""
    secret = str(settings.SECRET_KEY).encode()
    message = "\n".join([_PURPOSE, kind, source, subject])
    return hmac.new(secret, message.encode(), hashlib.sha256).hexdigest()


def keep_out(keys: Iterable[str]) -> None:
    """Add identities to the list. One that is on it already stays as it is.

    Args:
        keys: The keys of the identities.
    """
    # In one order, because two erasures can add the same key: a platform can be registered twice.
    ErasedImportKey.objects.bulk_create(
        [ErasedImportKey(key_hash=key) for key in sorted(set(keys))], ignore_conflicts=True
    )


def kept_out(keys: Iterable[str]) -> set[str]:
    """Return which of these identities are on the list.

    Args:
        keys: The keys of the identities.

    Returns:
        The keys that are listed.
    """
    listed = ErasedImportKey.objects.filter(key_hash__in=set(keys))
    return set(listed.values_list("key_hash", flat=True))
