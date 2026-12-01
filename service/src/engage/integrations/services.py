"""Public API tokens, and signed webhook deliveries that run as background jobs.

A webhook delivery is a job of kind ``WEBHOOK_DELIVER_JOB``. Its payload carries the endpoint id,
the event type, a delivery id that stays the same across retries, and the exact JSON body that
was signed. The secret never goes into a job row: it is opened when the delivery is sent.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from engage import secret_store
from engage.audit.services import record
from engage.http_guard import (
    REASON_HOST_REFUSED,
    REASON_UNRESOLVABLE,
    GuardedResponse,
    GuardError,
    guarded_request,
    parse_target,
    resolve_pinned,
)
from engage.jobs.services import enqueue
from engage.secret_store import SecretStoreError

from .models import ApiScope, ApiToken, WebhookEndpoint, WebhookEventType

if TYPE_CHECKING:
    from engage.accounts.models import User

logger = logging.getLogger(__name__)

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


WEBHOOK_DELIVER_JOB = "webhook.deliver"
WEBHOOK_FAILURES_TO_DISABLE = 10
WEBHOOK_TIMEOUT_SECONDS = 10.0
WEBHOOK_MAX_RESPONSE_BYTES = 1_048_576
WEBHOOK_SECRET_BYTES = 32
WEBHOOK_NAME_MAX = 120
WEBHOOK_SIGNATURE_HEADER = "Engage-Signature"
WEBHOOK_EVENT_HEADER = "Engage-Event"
WEBHOOK_DELIVERY_HEADER = "Engage-Delivery"
_URL_REFUSAL_MESSAGES = {
    REASON_HOST_REFUSED: "The URL must point to a public address, not a private or local one.",
    REASON_UNRESOLVABLE: "The host name of the URL does not resolve.",
}
_URL_REFUSAL_DEFAULT = (
    "Use an https URL with a host name or public address, without credentials or a fragment."
)


def _allow_http() -> bool:
    """Say whether plain http URLs are acceptable. They are a development convenience.

    Returns:
        True only under DEBUG.
    """
    return bool(settings.DEBUG)


def _allow_private() -> bool:
    """Say whether loopback and private addresses are acceptable.

    It needs DEBUG, and settings refuse ``ENGAGE_DR_ALLOW_PRIVATE_HOSTS`` without DEBUG, so a
    production process never has it. Connectors and Dynamic Registration use the same switch.

    Returns:
        True only under DEBUG with ``ENGAGE_DR_ALLOW_PRIVATE_HOSTS`` set.
    """
    return bool(settings.DEBUG) and bool(getattr(settings, "ENGAGE_DR_ALLOW_PRIVATE_HOSTS", False))


def validate_webhook_url(url: str) -> str:
    """Vet a webhook URL with the outbound HTTP guard before it is saved.

    The URL must be https (http only under DEBUG), must name no credentials or fragment, and
    every address its host resolves to must be public.

    Args:
        url: The URL the staff member entered.

    Returns:
        The URL, stripped of surrounding whitespace.

    Raises:
        ValidationError: If the URL is refused, with a message that does not repeat the URL.
    """
    clean = url.strip()
    try:
        target = parse_target(clean, allow_http=_allow_http())
        resolve_pinned(target.host, target.port, allow_private=_allow_private())
    except GuardError as err:
        raise ValidationError(_URL_REFUSAL_MESSAGES.get(err.reason, _URL_REFUSAL_DEFAULT)) from None
    return clean


def sign_webhook_body(secret: str, body: bytes, timestamp: int) -> str:
    """Compute the HMAC-SHA256 signature over ``"<timestamp>.<body>"``.

    Args:
        secret: The endpoint's signing secret.
        body: The exact request body bytes.
        timestamp: Unix time in seconds, as sent in the ``t=`` part of the header.

    Returns:
        64 lower-case hexadecimal characters.
    """
    message = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def create_webhook_endpoint(
    actor: User,
    *,
    name: str,
    url: str,
    events: list[str],
    active: bool = True,
) -> tuple[WebhookEndpoint, str]:
    """Create a webhook endpoint with a new signing secret, returned once.

    Args:
        actor: Staff user creating the endpoint.
        name: Label for the endpoint.
        url: Delivery URL, vetted by ``validate_webhook_url``.
        events: Event types to subscribe to. Each must be a ``WebhookEventType`` value.
        active: Whether deliveries start at once.

    Returns:
        The stored endpoint and the plaintext secret. Only the encrypted copy is stored.

    Raises:
        ValidationError: If the name, events or URL are invalid, or no secret key is configured.
    """
    clean_name = name.strip()
    if not clean_name or len(clean_name) > WEBHOOK_NAME_MAX:
        raise ValidationError("Give the endpoint a name of up to 120 characters.")
    clean_events = sorted(set(events))
    if not clean_events or not set(clean_events) <= set(WebhookEventType.values):
        raise ValidationError("Choose at least one valid event type.")
    clean_url = validate_webhook_url(url)
    secret = secrets.token_urlsafe(WEBHOOK_SECRET_BYTES)
    try:
        sealed = secret_store.encrypt(secret)
    except SecretStoreError as err:
        raise ValidationError(err.detail) from None
    endpoint = WebhookEndpoint.objects.create(
        name=clean_name,
        url=clean_url,
        secret_encrypted=sealed,
        events=clean_events,
        active=active,
        created_by=actor,
    )
    record(
        "webhook.created",
        endpoint,
        actor=actor,
        changes={"name": clean_name, "events": clean_events, "active": active},
    )
    return endpoint, secret


def set_webhook_active(actor: User | None, endpoint: WebhookEndpoint, *, active: bool) -> None:
    """Enable or disable an endpoint. Enabling clears the failure count and the disable time.

    Args:
        actor: Staff user making the change.
        endpoint: The endpoint to change.
        active: The new state.
    """
    if active:
        if endpoint.active:
            return
        endpoint.active = True
        endpoint.disabled_at = None
        endpoint.failure_count = 0
        endpoint.save(update_fields=["active", "disabled_at", "failure_count"])
        record("webhook.enabled", endpoint, actor=actor, changes={"name": endpoint.name})
        return
    if not endpoint.active:
        return
    endpoint.active = False
    endpoint.disabled_at = timezone.now()
    endpoint.save(update_fields=["active", "disabled_at"])
    record(
        "webhook.disabled",
        endpoint,
        actor=actor,
        changes={"name": endpoint.name, "reason": "staff"},
    )


def emit_webhook_event(
    event_type: WebhookEventType | str,
    *,
    object_id: str,
    data: dict[str, Any],
) -> None:
    """Queue one signed delivery per active endpoint subscribed to an event, once it commits.

    The body is built now, from the values the caller passes, so a later change to the row does
    not alter what was announced. A rolled-back transaction queues nothing.

    Args:
        event_type: The event that happened, a ``WebhookEventType`` value.
        object_id: Identifier of the changed object, used in the dedupe key.
        data: Minimal, JSON-serializable public fields and ids for the event.
    """
    occurred_at = timezone.now()
    version = occurred_at.isoformat()
    event_id = str(uuid.uuid4())
    body = json.dumps(
        {
            "id": event_id,
            "type": str(event_type),
            "created_at": version,
            "data": data,
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    kind = str(event_type)

    def queue_deliveries() -> None:
        # This runs after the change has committed. Nothing may escape into the request that
        # made the change, so a failure is logged and the delivery is lost, not the request.
        try:
            for endpoint in WebhookEndpoint.objects.filter(active=True):
                if kind not in endpoint.events:
                    continue
                try:
                    enqueue(
                        WEBHOOK_DELIVER_JOB,
                        {
                            "endpoint_id": str(endpoint.pk),
                            "event_type": kind,
                            "delivery_id": str(uuid.uuid4()),
                            "body": body,
                        },
                        dedupe_key=f"webhook:{endpoint.pk}:{kind}:{object_id}:{version}"[:255],
                    )
                except Exception as exc:
                    logger.warning("Webhook delivery not queued (%s)", type(exc).__name__)
        except Exception as exc:
            logger.warning("Webhook deliveries not queued (%s)", type(exc).__name__)

    transaction.on_commit(queue_deliveries)


class WebhookDeliveryError(Exception):
    """A receiver answered with a status other than 2xx. The job queue retries the delivery."""


class WebhookSecretUnavailableError(Exception):
    """The endpoint's signing secret cannot be opened with the configured keys.

    The fault is in the operator's keys, not the receiver's, so the job queue retries the
    delivery and the failure is not counted toward auto-disable.
    """


def _secret_opens(sealed: str) -> bool:
    """Say whether a stored signing secret can be opened with the configured keys.

    Args:
        sealed: The stored Fernet token of the secret.

    Returns:
        True when a configured key opens it.
    """
    try:
        secret_store.decrypt(sealed)
    except SecretStoreError:
        return False
    return True


def deliver_webhook(payload: dict[str, Any]) -> None:
    """Background handler: POST one signed event to one endpoint.

    The endpoint is read again, so a disabled, deleted or unsubscribed endpoint gets nothing. The
    signature is made fresh for each attempt, and the delivery id stays the same across retries.

    Args:
        payload: ``endpoint_id``, ``event_type``, ``delivery_id`` and ``body`` from the queue.

    Raises:
        WebhookDeliveryError: If the receiver answers with a status other than 2xx.
        GuardError: If the URL is refused now, or the response is redirected or too large.
        WebhookSecretUnavailableError: If the stored secret cannot be opened with the keys.
    """
    endpoint_id = payload.get("endpoint_id")
    event_type = payload.get("event_type")
    delivery_id = payload.get("delivery_id")
    body = payload.get("body")
    if not (
        isinstance(endpoint_id, str)
        and isinstance(event_type, str)
        and isinstance(delivery_id, str)
        and isinstance(body, str)
    ):
        return
    endpoint = WebhookEndpoint.objects.filter(pk=endpoint_id).first()
    if endpoint is None or not endpoint.active or event_type not in endpoint.events:
        return
    try:
        secret = secret_store.decrypt(endpoint.secret_encrypted)
    except SecretStoreError as err:
        logger.error(
            "Webhook endpoint %s not sent: its signing secret cannot be opened (%s). "
            "Check ENGAGE_SECRETS_KEYS.",
            endpoint.pk,
            err.code,
        )
        raise WebhookSecretUnavailableError(err.code) from None
    raw_body = body.encode("utf-8")
    timestamp = int(time.time())
    signature = sign_webhook_body(secret, raw_body, timestamp)
    response: GuardedResponse = guarded_request(
        "POST",
        endpoint.url,
        max_bytes=WEBHOOK_MAX_RESPONSE_BYTES,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Engage-Webhooks",
            WEBHOOK_EVENT_HEADER: event_type,
            WEBHOOK_DELIVERY_HEADER: delivery_id,
            WEBHOOK_SIGNATURE_HEADER: f"t={timestamp},v1={signature}",
        },
        body=raw_body,
        allow_http=_allow_http(),
        allow_private=_allow_private(),
        timeout=(WEBHOOK_TIMEOUT_SECONDS, WEBHOOK_TIMEOUT_SECONDS),
        total_deadline=WEBHOOK_TIMEOUT_SECONDS,
    )
    if not 200 <= response.status_code < 300:
        raise WebhookDeliveryError(f"Receiver answered {response.status_code}.")
    WebhookEndpoint.objects.filter(pk=endpoint.pk).update(failure_count=0)


def record_webhook_delivery_failure(payload: dict[str, Any]) -> None:
    """Count a delivery that failed for its last time, and disable the endpoint at the limit.

    The count is one atomic UPDATE. Disabling is a second conditional UPDATE, so when several
    failures land together the endpoint is disabled, and audited, exactly once. A failure caused by
    a signing secret that cannot be opened is not counted: the key is at fault, not the receiver.

    Args:
        payload: The payload of the failed delivery job.
    """
    endpoint_id = payload.get("endpoint_id")
    if not isinstance(endpoint_id, str):
        return
    sealed = (
        WebhookEndpoint.objects.filter(pk=endpoint_id)
        .values_list("secret_encrypted", flat=True)
        .first()
    )
    if sealed is not None and not _secret_opens(sealed):
        return
    WebhookEndpoint.objects.filter(pk=endpoint_id).update(failure_count=F("failure_count") + 1)
    disabled = WebhookEndpoint.objects.filter(
        pk=endpoint_id,
        active=True,
        failure_count__gte=WEBHOOK_FAILURES_TO_DISABLE,
    ).update(active=False, disabled_at=timezone.now())
    if not disabled:
        return
    endpoint = WebhookEndpoint.objects.get(pk=endpoint_id)
    record(
        "webhook.disabled",
        endpoint,
        changes={"name": endpoint.name, "reason": "consecutive_failures"},
    )
