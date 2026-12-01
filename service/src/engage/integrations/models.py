"""Database models for public API tokens and outbound webhook endpoints."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models


class ApiScope(models.TextChoices):
    """Read scopes a public API token may carry. Each one opens only the data it names."""

    READ_EVENTS = "read:events", "Read published campus events"
    READ_ORGANIZATIONS = "read:organizations", "Read listed, active organizations"


class WebhookEventType(models.TextChoices):
    """Event types a webhook endpoint may subscribe to."""

    EVENT_PUBLISHED = "event.published", "Event published"
    EVENT_UPDATED = "event.updated", "Event updated"
    EVENT_CANCELLED = "event.cancelled", "Event cancelled"
    REGISTRATION_CREATED = "registration.created", "Registration created"
    REGISTRATION_CANCELLED = "registration.cancelled", "Registration cancelled"
    ATTENDANCE_RECORDED = "attendance.recorded", "Attendance recorded"
    ATTENDANCE_VOIDED = "attendance.voided", "Attendance voided"
    MEMBERSHIP_CHANGED = "membership.changed", "Membership changed"


class ApiToken(models.Model):
    """Read-only bearer token for the public API. Only its SHA-256 digest is stored."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="api_tokens_created",
    )
    # The first eight characters of the token, shown in admin so a token can be told apart.
    token_prefix = models.CharField(max_length=8)
    token_hash = models.CharField(max_length=64, unique=True)
    scopes = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "id")

    def __str__(self) -> str:
        """Return the name and visible prefix. The digest and the token never appear."""
        return f"{self.name} ({self.token_prefix})"

    def has_scope(self, scope: str) -> bool:
        """Say whether the token carries a scope.

        Args:
            scope: A scope value such as ``read:events``.

        Returns:
            True when the scope was granted when the token was issued.
        """
        return scope in self.scopes


class WebhookEndpoint(models.Model):
    """An https URL that receives signed JSON deliveries for the subscribed event types."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)
    url = models.URLField(max_length=2048)
    # Fernet token of the signing secret. Read only through integrations.services.
    secret_encrypted = models.CharField(max_length=512, blank=True, default="")
    events = models.JSONField(default=list, blank=True)
    active = models.BooleanField(default=True)
    failure_count = models.PositiveIntegerField(default=0)
    disabled_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="webhook_endpoints_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "id")

    def __str__(self) -> str:
        """Return the endpoint name. The URL is left out because it may carry a credential."""
        return self.name
