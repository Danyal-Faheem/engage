"""Key generation, rotation, and JWKS management for LTI 1.3 tool signing keys."""

from __future__ import annotations

import base64
import secrets
from datetime import datetime, timedelta
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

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


def rotate_tool_key(*, if_missing: bool = False) -> ToolKey | None:
    """Rotate tool signing key, retiring current active key and activating a new one.

    Args:
        if_missing: If True and an active key exists, do nothing and return None.

    Returns:
        The newly created and activated ToolKey, or None if skipped due to if_missing.
    """
    now = timezone.now()
    with transaction.atomic():
        active_keys = list(ToolKey.objects.select_for_update().filter(is_active=True))
        if if_missing and active_keys:
            return None

        for key in active_keys:
            key.is_active = False
            key.retired_at = now
            key.save(update_fields=["is_active", "retired_at"])

        kid = f"engage-{secrets.token_urlsafe(16)}"
        pem, jwk = generate_tool_key_pair(kid=kid)

        new_key = ToolKey.objects.create(
            kid=kid,
            private_key_pem=pem,
            public_jwk=jwk,
            is_active=True,
            activated_at=now,
        )
    return new_key


class MissingToolKeyError(RuntimeError):
    """Raised when a response must be signed but no LTI tool key is active."""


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


def active_and_recent_public_jwks(now: datetime | None = None) -> list[dict[str, Any]]:
    """Retrieve public JWKs for currently active keys and keys retired within 7 days.

    Args:
        now: Optional reference timestamp.

    Returns:
        List of public JWK dictionaries ordered by activation timestamp descending.
    """
    current_time = now or timezone.now()
    cutoff = current_time - timedelta(days=7)
    keys = ToolKey.objects.filter(Q(is_active=True) | Q(retired_at__gte=cutoff)).order_by(
        "-activated_at"
    )
    return [k.public_jwk for k in keys]


get_public_jwks = active_and_recent_public_jwks
