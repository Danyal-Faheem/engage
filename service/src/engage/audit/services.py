"""Service helpers for recording sanitized, append-only audit events."""

from __future__ import annotations

import hashlib
import hmac
import uuid
from collections.abc import Mapping
from datetime import date, datetime
from enum import Enum
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.db import models

from .context import get_audit_context
from .models import AuditEvent

if TYPE_CHECKING:
    from engage.accounts.models import User
    from engage.organizations.models import Organization

_SENSITIVE_KEY_SUBSTRINGS: tuple[str, ...] = (
    "secret",
    "token",
    "password",
    "pin",
    "key",
    "authorization",
    "cookie",
    "assertion",
    "signature",
    "pem",
    "private",
)


def hash_ip(raw_ip: str) -> str:
    """Compute a keyed HMAC-SHA256 digest of a client IP address.

    Args:
        raw_ip: Raw client IP string, or empty string when unknown.

    Returns:
        Hex-encoded HMAC-SHA256 digest, or ``""`` when ``raw_ip`` is blank.
    """
    cleaned = raw_ip.strip()
    if not cleaned:
        return ""
    secret = str(settings.SECRET_KEY).encode("utf-8")
    return hmac.new(secret, cleaned.encode("utf-8"), hashlib.sha256).hexdigest()


def _is_sensitive_key(key: str) -> bool:
    """Return whether a change-dict key name indicates sensitive material."""
    lowered = key.lower()
    return any(sub in lowered for sub in _SENSITIVE_KEY_SUBSTRINGS)


def _sanitize_value(value: Any) -> Any:
    """Recursively sanitize and JSON-normalize an arbitrary change value."""
    if isinstance(value, Mapping):
        return {
            str(k): "[REDACTED]" if _is_sensitive_key(str(k)) else _sanitize_value(v)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [_sanitize_value(item) for item in value]
    if isinstance(value, Enum):
        return _sanitize_value(value.value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, models.Model):
        return str(value.pk) if value.pk is not None else ""
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def _sanitize_changes(changes: Mapping[str, Any] | None) -> dict[str, Any]:
    """Redact sensitive keys and serialize values for JSON storage.

    Args:
        changes: Optional mapping of field changes or event metadata.

    Returns:
        JSON-safe dictionary with sensitive keys replaced by ``"[REDACTED]"``.
    """
    if not changes:
        return {}
    return {
        str(key): "[REDACTED]" if _is_sensitive_key(str(key)) else _sanitize_value(value)
        for key, value in changes.items()
    }


def _infer_organization(obj: models.Model | None) -> Organization | None:
    """Infer the scoping organization for an audited model instance when applicable."""
    if obj is None:
        return None
    from engage.organizations.models import Organization

    if isinstance(obj, Organization):
        return obj
    org = getattr(obj, "organization", None)
    if isinstance(org, Organization):
        return org
    event = getattr(obj, "event", None)
    if event is not None:
        event_org = getattr(event, "organization", None)
        if isinstance(event_org, Organization):
            return event_org
    registration = getattr(obj, "registration", None)
    if registration is not None:
        reg_event = getattr(registration, "event", None)
        if reg_event is not None:
            reg_org = getattr(reg_event, "organization", None)
            if isinstance(reg_org, Organization):
                return reg_org
    return None


def record(
    action: str,
    obj: models.Model | None,
    *,
    actor: User | None = None,
    actor_kind: str | None = None,
    organization: Organization | None = None,
    changes: Mapping[str, Any] | None = None,
    request_id: str | None = None,
    ip_address: str | None = None,
) -> AuditEvent:
    """Create and persist an append-only :class:`AuditEvent`.

    Args:
        action: Dotted action slug (for example ``"membership.removed"``).
        obj: Target Django model instance affected by the action, or ``None``.
        actor: Acting authenticated :class:`~engage.accounts.models.User`, if any.
        actor_kind: Explicit :class:`AuditEvent.ActorKind` value; inferred when omitted.
        organization: Scoping :class:`~engage.organizations.models.Organization`, inferred from
            ``obj`` when omitted.
        changes: Optional change or context dictionary (secrets are redacted automatically).
        request_id: Explicit correlation ID; defaults to the active audit context.
        ip_address: Explicit client IP; defaults to the active audit context.

    Returns:
        The newly persisted :class:`AuditEvent` instance.
    """
    ctx_request_id, ctx_ip = get_audit_context()
    resolved_request_id = (request_id if request_id is not None else ctx_request_id)[:128]
    resolved_ip = ip_address if ip_address is not None else ctx_ip

    resolved_actor: User | None = None
    if (
        actor is not None
        and getattr(actor, "is_authenticated", True)
        and getattr(actor, "pk", None) is not None
    ):
        resolved_actor = actor

    if actor_kind is not None:
        resolved_actor_kind = actor_kind
    elif resolved_actor is not None:
        resolved_actor_kind = AuditEvent.ActorKind.USER
    else:
        resolved_actor_kind = AuditEvent.ActorKind.SYSTEM

    if obj is not None:
        object_type = f"{obj._meta.app_label}.{obj._meta.model_name}"[:64]
        object_id = str(obj.pk)[:128] if obj.pk is not None else ""
    else:
        object_type = ""
        object_id = ""

    resolved_org = organization if organization is not None else _infer_organization(obj)
    sanitized_changes = _sanitize_changes(changes)

    return AuditEvent.objects.create(
        actor=resolved_actor,
        actor_kind=resolved_actor_kind,
        action=action[:96],
        object_type=object_type,
        object_id=object_id,
        organization=resolved_org,
        changes=sanitized_changes,
        request_id=resolved_request_id,
        ip_hash=hash_ip(resolved_ip),
    )
