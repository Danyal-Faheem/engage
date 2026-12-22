"""Key generation, rotation, and JWKS management for LTI 1.3 tool signing keys."""

from __future__ import annotations

import base64
import secrets
from datetime import datetime, timedelta
from typing import Any, cast

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from engage import secret_store
from engage.secret_store import SecretStoreError

from .models import ToolKey


def _int_to_base64url(val: int) -> str:
    """Encode an integer into unpadded base64url format.

    Args:
        val: Positive integer to encode.

    Returns:
        Unpadded base64url-encoded string.
    """
    byte_length = (val.bit_length() + 7) // 8
    val_bytes = val.to_bytes(byte_length, byteorder="big")
    return base64.urlsafe_b64encode(val_bytes).decode("ascii").rstrip("=")


@sensitive_variables("pem")
def generate_tool_key_pair(*, kid: str | None = None) -> tuple[str, dict[str, str]]:
    """Generate an RSA 2048 key pair and serialize to PEM and JWK formats.

    Args:
        kid: Optional key identifier; generates random urlsafe token if omitted.

    Returns:
        Tuple of (private_key_pem, public_jwk_dict).
    """
    key_id = kid or f"engage-{secrets.token_urlsafe(16)}"
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")

    public_numbers = private_key.public_key().public_numbers()
    n_b64 = _int_to_base64url(public_numbers.n)
    e_b64 = _int_to_base64url(public_numbers.e)

    jwk = {
        "kty": "RSA",
        "n": n_b64,
        "e": e_b64,
        "kid": key_id,
        "alg": "RS256",
        "use": "sig",
    }
    return pem, jwk


@sensitive_variables("pem")
def rotate_tool_key(*, if_missing: bool = False) -> ToolKey | None:
    """Rotate tool signing key, retiring current active key and activating a new one.

    The key being retired is never decrypted, so this also replaces a key that cannot be read.

    Args:
        if_missing: If True and an active key exists, do nothing and return None.

    Returns:
        The newly created and activated ToolKey, or None if skipped due to if_missing.

    Raises:
        SecretStoreError: If ENGAGE_SECRETS_KEY is missing or invalid. Nothing is changed then.
        IntegrityError: If another rotation finished first. This one changes nothing then.
    """
    now = timezone.now()
    try:
        with transaction.atomic():
            active_keys = list(ToolKey.objects.select_for_update().filter(is_active=True))
            if if_missing and active_keys:
                return None

            for key in active_keys:
                key.is_active = False
                key.retired_at = now
                key.save(update_fields=["is_active", "retired_at"])
            # Only the public half of a retired key is still served, so no private half is kept.
            ToolKey.objects.filter(is_active=False).update(private_key_encrypted="")

            kid = f"engage-{secrets.token_urlsafe(16)}"
            pem, jwk = generate_tool_key_pair(kid=kid)

            new_key = ToolKey.objects.create(
                kid=kid,
                private_key_encrypted=secret_store.encrypt(pem),
                public_jwk=jwk,
                is_active=True,
                activated_at=now,
            )
    except IntegrityError:
        # Another rotation activated its key first, so this one was undone.
        if if_missing and ToolKey.objects.filter(is_active=True).exists():
            return None
        raise
    return new_key


class MissingToolKeyError(RuntimeError):
    """Raised when a response must be signed but no LTI tool key is active."""


class UnreadableToolKeyError(MissingToolKeyError):
    """Raised when a tool key exists but its private half cannot be decrypted."""


def get_active_tool_key() -> ToolKey:
    """Retrieve the currently active ToolKey for signing.

    Returns:
        The active ToolKey instance.

    Raises:
        MissingToolKeyError: If no active tool key is configured in the database.
    """
    active = ToolKey.objects.filter(is_active=True).first()
    if active is None:
        raise MissingToolKeyError(
            "No active LTI tool key configured. Run engage_rotate_tool_key --if-missing."
        )
    return active


@sensitive_variables()
def signing_key(tool_key: ToolKey) -> rsa.RSAPrivateKey:
    """Decrypt the private half of a tool key for signing.

    The result is a key object rather than PEM text, so the text cannot end up in an error report
    of the code that signs with it.

    Args:
        tool_key: The key to sign with, normally the active one.

    Returns:
        The RSA private key.

    Raises:
        UnreadableToolKeyError: If ENGAGE_SECRETS_KEY is missing, invalid or not the key that
            encrypted this one, or if the key is retired and has no private half left.
    """
    try:
        private_key = serialization.load_pem_private_key(
            secret_store.decrypt(tool_key.private_key_encrypted).encode("ascii"), password=None
        )
    except (SecretStoreError, ValueError):
        raise UnreadableToolKeyError(
            f"LTI tool key {tool_key.kid} cannot be decrypted with ENGAGE_SECRETS_KEY. Restore the "
            "key that encrypted it, or run engage_rotate_tool_key to replace it."
        ) from None
    return cast(rsa.RSAPrivateKey, private_key)


def active_and_recent_public_jwks(now: datetime | None = None) -> list[dict[str, Any]]:
    """Retrieve public JWKs for currently active keys and keys retired within 7 days.

    Args:
        now: Optional reference timestamp.

    Returns:
        List of public JWK dictionaries ordered by activation timestamp descending.
    """
    current_time = now or timezone.now()
    cutoff = current_time - timedelta(days=7)
    # Loads the public halves only, so publishing them never touches private key data.
    return list(
        ToolKey.objects.filter(Q(is_active=True) | Q(retired_at__gte=cutoff))
        .order_by("-activated_at")
        .values_list("public_jwk", flat=True)
    )


get_public_jwks = active_and_recent_public_jwks
