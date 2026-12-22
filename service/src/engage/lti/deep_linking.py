"""LTI 1.3 Deep Linking 2.0 response generation and cryptographic signing."""

from __future__ import annotations

import secrets
from typing import Any

import jwt
from django.conf import settings
from django.utils import timezone

from .models import DeepLinkSession, ToolKey
from .tool_keys import get_active_tool_key, signing_key


class DeepLinkNotConfiguredError(RuntimeError):
    """Raised when this server cannot build a Deep Linking response, such as with no public URL."""


CONTENT_ITEMS_CLAIM = "https://purl.imsglobal.org/spec/lti-dl/claim/content_items"
DATA_CLAIM = "https://purl.imsglobal.org/spec/lti-dl/claim/data"
DEPLOYMENT_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/deployment_id"
MESSAGE_TYPE_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/message_type"
VERSION_CLAIM = "https://purl.imsglobal.org/spec/lti/claim/version"


def sign_deep_linking_response(
    session: DeepLinkSession,
    items: list[dict[str, Any]],
    *,
    tool_key: ToolKey | None = None,
) -> str:
    """Construct and sign an LTI 1.3 Deep Linking Response JWT.

    Args:
        session: Active DeepLinkSession containing deployment and platform settings.
        items: List of dictionary items containing title, text, and target (e.g. org:<uuid>).
        tool_key: Optional ToolKey instance; defaults to active ToolKey in database.

    Returns:
        RS256-signed JWT string ready for platform POST form submission.

    Raises:
        DeepLinkNotConfiguredError: If ENGAGE_PUBLIC_BASE_URL is not set, so the launch URL
            would be relative and the LMS could not open it.
        MissingToolKeyError: If no tool key is active and none is passed in, or if the key cannot
            be decrypted.
    """
    key = tool_key or get_active_tool_key()
    base_url = settings.ENGAGE_PUBLIC_BASE_URL.rstrip("/")
    if not base_url:
        raise DeepLinkNotConfiguredError("ENGAGE_PUBLIC_BASE_URL is not set.")
    launch_url = f"{base_url}/lti/launch/"

    content_items: list[dict[str, Any]] = []
    for item in items:
        content_item: dict[str, Any] = {
            "type": "ltiResourceLink",
            "title": item["title"],
            "text": item.get("text", ""),
            "url": launch_url,
            "custom": {"engage_target": item["target"]},
            "window": {"targetName": "_blank"},
        }
        if item.get("line_item"):
            content_item["lineItem"] = item["line_item"]
        content_items.append(content_item)

    now_ts = int(timezone.now().timestamp())
    payload: dict[str, Any] = {
        "iss": session.registration.client_id,
        "aud": session.registration.issuer,
        "iat": now_ts,
        "exp": now_ts + 300,
        "nonce": secrets.token_urlsafe(16),
        DEPLOYMENT_CLAIM: session.deployment.deployment_id,
        MESSAGE_TYPE_CLAIM: "LtiDeepLinkingResponse",
        VERSION_CLAIM: "1.3.0",
        CONTENT_ITEMS_CLAIM: content_items,
    }

    if session.data:
        payload[DATA_CLAIM] = session.data

    return jwt.encode(
        payload,
        signing_key(key),
        algorithm="RS256",
        headers={"kid": key.kid, "alg": "RS256", "typ": "JWT"},
    )
