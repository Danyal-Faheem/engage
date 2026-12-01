"""Web Push adapter: VAPID settings, endpoint and key checks, key generation, and pywebpush.

Business rules (who gets a push, what is stored, when a subscription is removed) live in
``services.py``. This module only talks to the push service.
"""

from __future__ import annotations

import base64
import binascii
import functools
import json
import logging
import re
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.conf import settings
from py_vapid import Vapid
from pywebpush import WebPushException, webpush

logger = logging.getLogger("engage.notifications")

# Job kind that sends one push to one device subscription. Registered in notifications/apps.py.
PUSH_SEND_JOB = "notifications.push_send"
# A push the device does not take within this many seconds is dropped. Reminders are only useful
# close to their event, so a stale one should not arrive late.
PUSH_TTL_SECONDS = 3600
PUSH_TIMEOUT_SECONDS = 10.0
PUSH_MAX_ATTEMPTS = 5

# The endpoint is a URL a browser supplies and the worker then POSTs to, so an arbitrary URL
# would let a signed-in user aim the worker at any host. Only the push services that browsers
# use are accepted; a host matches when it equals the entry or ends with ".<entry>".
PUSH_SERVICE_HOSTS: tuple[str, ...] = (
    "fcm.googleapis.com",
    "push.services.mozilla.com",
    "push.apple.com",
    "notify.windows.com",
)
_BASE64URL = re.compile(r"[A-Za-z0-9_-]+")
_P256_UNCOMPRESSED_POINT_BYTES = 65
_AUTH_SECRET_BYTES = 16


# Answers after which the push service will not take this subscription, however often it is tried:
# 400 (the request or keys are refused), 401 and 403 (the VAPID signature is refused), 404 and 410
# (the endpoint is gone) and 413 (the payload is too large). Rate limits, server errors and network
# failures are not listed, so their jobs are retried.
PERMANENT_PUSH_STATUSES: frozenset[int] = frozenset({400, 401, 403, 404, 410, 413})


class PushEndpointGone(Exception):  # noqa: N818 - named for the condition, not an error class
    """The push service permanently refused this subscription, so retrying cannot help."""


def _b64url_encode(raw: bytes) -> str:
    """Encode bytes as unpadded base64url, the form browsers and py_vapid accept.

    Args:
        raw: Bytes to encode.

    Returns:
        The unpadded base64url text.
    """
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes | None:
    """Decode unpadded base64url, returning None for anything that is not base64url.

    Args:
        value: Text from the browser.

    Returns:
        The decoded bytes, or None when the text is not valid base64url.
    """
    if not _BASE64URL.fullmatch(value):
        return None
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (binascii.Error, ValueError):
        return None


def generate_vapid_keys() -> tuple[str, str]:
    """Create a new P-256 VAPID key pair in the form the environment variables expect.

    Returns:
        ``(public_key, private_key)``: the uncompressed public point and the 32-byte private
        scalar, both unpadded base64url. Keep the private key secret.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    private_raw = key.private_numbers().private_value.to_bytes(32, "big")
    public_raw = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return _b64url_encode(public_raw), _b64url_encode(private_raw)


@functools.lru_cache(maxsize=4)
def _vapid_is_usable(public_key: str, private_key: str, subject: str) -> bool:
    """Check the three VAPID settings together, logging why they are rejected.

    Cached on the values, so a broken configuration logs once per process rather than per push.

    Args:
        public_key: ``ENGAGE_VAPID_PUBLIC_KEY``.
        private_key: ``ENGAGE_VAPID_PRIVATE_KEY``.
        subject: ``ENGAGE_VAPID_SUBJECT``.

    Returns:
        True only when all three are set, the subject is a mailto or https URL, and the public key
        is the one that belongs to the private key.
    """
    if not (public_key or private_key or subject):
        return False
    if not (public_key and private_key and subject):
        logger.warning(
            "Web push is disabled: set ENGAGE_VAPID_PUBLIC_KEY, ENGAGE_VAPID_PRIVATE_KEY and "
            "ENGAGE_VAPID_SUBJECT together."
        )
        return False
    if not (subject.startswith("mailto:") or subject.startswith("https://")):
        logger.warning(
            "Web push is disabled: ENGAGE_VAPID_SUBJECT must be a mailto: or https: URL."
        )
        return False
    try:
        vapid = Vapid.from_string(private_key)
        derived = vapid.public_key.public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
    except Exception:
        logger.warning("Web push is disabled: ENGAGE_VAPID_PRIVATE_KEY is not a valid P-256 key.")
        return False
    if _b64url_encode(derived) != public_key.rstrip("="):
        logger.warning(
            "Web push is disabled: ENGAGE_VAPID_PUBLIC_KEY does not match the private key."
        )
        return False
    return True


def push_enabled() -> bool:
    """Say whether web push is configured and usable on this server.

    Returns:
        True when the VAPID settings are complete and consistent. False disables push everywhere:
        no subscriptions are offered and no push jobs are queued.
    """
    return _vapid_is_usable(
        str(getattr(settings, "ENGAGE_VAPID_PUBLIC_KEY", "") or ""),
        str(getattr(settings, "ENGAGE_VAPID_PRIVATE_KEY", "") or ""),
        str(getattr(settings, "ENGAGE_VAPID_SUBJECT", "") or ""),
    )


def validate_push_endpoint(endpoint: str) -> str:
    """Accept only an https URL on one of the known push services.

    Args:
        endpoint: The ``endpoint`` value from ``PushManager.subscribe``.

    Returns:
        The endpoint unchanged.

    Raises:
        ValueError: If the URL is not https, names credentials or a non-default port, or its host is
            not a known push service.
    """
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError as exc:
        raise ValueError("Not a valid push endpoint.") from exc
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or port not in (None, 443):
        raise ValueError("Push endpoints must be https URLs on the default port.")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Push endpoints must not contain credentials.")
    if not any(host == known or host.endswith("." + known) for known in PUSH_SERVICE_HOSTS):
        raise ValueError("Push endpoint is not from a supported push service.")
    return endpoint


def validate_subscription_keys(p256dh: str, auth: str) -> None:
    """Check the two keys the browser generated for a subscription.

    Args:
        p256dh: The device's P-256 public key, unpadded base64url.
        auth: The 16-byte authentication secret, unpadded base64url.

    Raises:
        ValueError: If either key is malformed, or p256dh is not a point on the P-256 curve.
    """
    point = _b64url_decode(p256dh)
    if point is None or len(point) != _P256_UNCOMPRESSED_POINT_BYTES or point[0] != 0x04:
        raise ValueError("p256dh must be an uncompressed P-256 public key.")
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    except ValueError as exc:
        raise ValueError("p256dh must be a point on the P-256 curve.") from exc
    secret = _b64url_decode(auth)
    if secret is None or len(secret) != _AUTH_SECRET_BYTES:
        raise ValueError("auth must be a 16-byte secret.")


def send_web_push(endpoint: str, p256dh: str, auth: str, *, title: str, url: str) -> None:
    """Send one push. The body carries only the title and the in-app path.

    Args:
        endpoint: The device's push service URL.
        p256dh: The device's public key.
        auth: The device's authentication secret.
        title: Short plain-text title.
        url: In-app path to open when the alert is clicked.

    Raises:
        PushEndpointGone: If the push service answers with a status in PERMANENT_PUSH_STATUSES.
        WebPushException: For any other rejected push, such as a rate limit or server error, which
            the job queue retries. Other transport errors propagate as they are.
    """
    payload = json.dumps({"title": title, "url": url}, separators=(",", ":"))
    try:
        webpush(
            subscription_info={"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}},
            data=payload,
            vapid_private_key=str(settings.ENGAGE_VAPID_PRIVATE_KEY),
            vapid_claims={"sub": str(settings.ENGAGE_VAPID_SUBJECT)},
            ttl=PUSH_TTL_SECONDS,
            timeout=PUSH_TIMEOUT_SECONDS,
        )
    except WebPushException as exc:
        if exc.status_code in PERMANENT_PUSH_STATUSES:
            raise PushEndpointGone from exc
        raise
