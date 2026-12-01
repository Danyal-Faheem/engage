"""Rotating room codes and attendee pass tokens for QR check-in.

Every function here is pure: the caller supplies the decrypted event secret, the clock and the
submitted value. Nothing reads the database or a request, so the services keep the transaction
and lock boundaries and tests can pin time by passing ``now``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import uuid
from dataclasses import dataclass
from datetime import datetime

from django.conf import settings
from django.utils.crypto import salted_hmac

CODE_LENGTH = 8
CODE_WINDOW_SECONDS = 30
RECENT_WINDOWS = 10
SECRET_BYTES = 32

_BASE32_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
_PASS_SALT = "engage.checkin.pass.v1"
_PASS_TAG_BYTES = 16
_PASS_PAYLOAD_BYTES = 16 + 16 + 4  # registration id, event id, expiry (unix seconds)


@dataclass(frozen=True)
class PassClaims:
    """Fields a verified attendee pass token carries.

    Attributes:
        registration_id: Registration the pass belongs to.
        event_id: Event the pass is valid for.
        expires_at: Unix time (seconds) after which the pass is refused.
    """

    registration_id: uuid.UUID
    event_id: uuid.UUID
    expires_at: int


def new_secret() -> bytes:
    """Create a random room-code secret.

    Returns:
        ``SECRET_BYTES`` cryptographically random bytes.
    """
    return secrets.token_bytes(SECRET_BYTES)


def window_index(at: datetime) -> int:
    """Return the number of the 30-second window that contains an instant.

    Args:
        at: Aware instant.

    Returns:
        ``floor(unix_seconds / CODE_WINDOW_SECONDS)``.
    """
    return int(at.timestamp()) // CODE_WINDOW_SECONDS


def seconds_remaining(at: datetime) -> int:
    """Return how many whole seconds the window containing an instant still has.

    Args:
        at: Aware instant.

    Returns:
        A value from 1 to ``CODE_WINDOW_SECONDS``.
    """
    return CODE_WINDOW_SECONDS - (int(at.timestamp()) % CODE_WINDOW_SECONDS)


def code_for_window(secret: bytes, window: int) -> str:
    """Compute the room code for one window.

    Args:
        secret: The event's decrypted room-code secret.
        window: Window number from ``window_index``.

    Returns:
        ``CODE_LENGTH`` upper-case base32 characters (HMAC-SHA256, first 40 bits).
    """
    digest = hmac.new(secret, struct.pack(">Q", window), hashlib.sha256).digest()
    return base64.b32encode(digest[:5]).decode("ascii")


def accepted_codes(secret: bytes, at: datetime) -> tuple[str, str]:
    """Return the codes a check-in may use at an instant: the current and previous window.

    Args:
        secret: The event's decrypted room-code secret.
        at: Aware instant of the submission.

    Returns:
        The current code and the code of the window before it.
    """
    window = window_index(at)
    return code_for_window(secret, window), code_for_window(secret, window - 1)


def recent_codes(secret: bytes, at: datetime, windows: int = RECENT_WINDOWS) -> tuple[str, ...]:
    """Return the codes of the last few windows, the current one first.

    A code from one of these windows was on the screen moments ago. The check-in answers it as
    expired, and does not count it as a wrong guess.

    Args:
        secret: The event's decrypted room-code secret.
        at: Aware instant of the submission.
        windows: How many windows to include, counting the current one.

    Returns:
        ``windows`` codes, newest first.
    """
    window = window_index(at)
    return tuple(code_for_window(secret, window - offset) for offset in range(windows))


def normalise_code(value: object) -> str:
    """Return a submitted room code in canonical form, or an empty string when malformed.

    Spaces and hyphens are ignored and letters are upper-cased, so a code typed in lower case or
    grouped by hand still matches.

    Args:
        value: Raw code from the request body.

    Returns:
        ``CODE_LENGTH`` base32 characters, or "".
    """
    if not isinstance(value, str):
        return ""
    text = value.strip().upper().replace(" ", "").replace("-", "")
    if len(text) != CODE_LENGTH or any(char not in _BASE32_ALPHABET for char in text):
        return ""
    return text


def _pass_tag(payload: bytes, secret: str) -> bytes:
    """Authenticate a pass payload with an HMAC keyed from one Django secret.

    Args:
        payload: The unauthenticated pass bytes.
        secret: A Django secret key, the current one or a fallback.

    Returns:
        The first ``_PASS_TAG_BYTES`` of the HMAC.
    """
    return salted_hmac(_PASS_SALT, payload, secret=secret).digest()[:_PASS_TAG_BYTES]


def _pass_secrets() -> list[str]:
    """Return the Django secret keys that may sign or verify a pass, current key first.

    Returns:
        ``SECRET_KEY`` followed by the string entries of ``SECRET_KEY_FALLBACKS``, so a rotated
        key keeps passes valid while the old key remains a fallback.
    """
    fallbacks = [key for key in settings.SECRET_KEY_FALLBACKS if isinstance(key, str)]
    return [settings.SECRET_KEY, *fallbacks]


def issue_pass(registration_id: uuid.UUID, event_id: uuid.UUID, expires_at: int) -> str:
    """Sign an attendee pass token.

    The token holds only internal identifiers and an expiry, so a scanned code reveals no name.

    Args:
        registration_id: Registration the pass belongs to.
        event_id: Event the pass is valid for.
        expires_at: Unix time (seconds) after which the pass is refused.

    Returns:
        URL-safe base64 text of 52 bytes (about 70 characters).
    """
    payload = registration_id.bytes + event_id.bytes + struct.pack(">I", expires_at)
    raw = payload + _pass_tag(payload, settings.SECRET_KEY)
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def read_pass(token: object, now: datetime) -> PassClaims | None:
    """Verify an attendee pass token and return its claims.

    Args:
        token: Raw token from the request body.
        now: Aware instant of the check.

    Returns:
        The claims when the signature is valid and the pass has not expired, else None.
    """
    if not isinstance(token, str) or not token.isascii():
        return None
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    except ValueError:
        return None
    if len(raw) != _PASS_PAYLOAD_BYTES + _PASS_TAG_BYTES:
        return None
    payload, tag = raw[:_PASS_PAYLOAD_BYTES], raw[_PASS_PAYLOAD_BYTES:]
    matches = [hmac.compare_digest(_pass_tag(payload, secret), tag) for secret in _pass_secrets()]
    if not any(matches):
        return None
    expires_at = struct.unpack(">I", payload[32:36])[0]
    if int(now.timestamp()) >= expires_at:
        return None
    return PassClaims(
        registration_id=uuid.UUID(bytes=payload[:16]),
        event_id=uuid.UUID(bytes=payload[16:32]),
        expires_at=expires_at,
    )
