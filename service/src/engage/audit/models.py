"""Append-only audit event data model."""

from __future__ import annotations

import uuid
from typing import Any

from django.conf import settings
from django.db import models
from django.utils import timezone


class AuditEvent(models.Model):
    """Immutable, append-only record of a security or administrative action."""

    class ActorKind(models.TextChoices):
        """Classification of the actor that performed an audited action."""

        USER = "user", "User"
        SYSTEM = "system", "System"
        LMS_SYNC = "lms_sync", "LMS Sync"
        PLATFORM_PUSH = "platform_push", "Platform Push"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    at = models.DateTimeField(default=timezone.now, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_events",
    )
    actor_kind = models.CharField(
        max_length=24,
        choices=ActorKind.choices,
        default=ActorKind.USER,
    )
    action = models.CharField(max_length=96, db_index=True)
    object_type = models.CharField(max_length=64, db_index=True)
    object_id = models.CharField(max_length=128, db_index=True)
    organization = models.ForeignKey(
        "organizations.Organization",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_events",
    )
    changes = models.JSONField(default=dict)
    request_id = models.CharField(max_length=128, blank=True, default="", db_index=True)
    ip_hash = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        ordering = ("-at", "-id")
        indexes = [
            models.Index(fields=("organization", "-at"), name="audit_org_at_idx"),
            models.Index(fields=("action", "-at"), name="audit_action_at_idx"),
            models.Index(fields=("object_type", "object_id", "-at"), name="audit_object_at_idx"),
        ]

    def __str__(self) -> str:
        """Return a concise description of the audit event."""
        return f"{self.action} ({self.object_type}:{self.object_id})"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Persist a new audit event while refusing in-place updates.

        Args:
            *args: Positional arguments forwarded to ``models.Model.save``.
            **kwargs: Keyword arguments forwarded to ``models.Model.save``.

        Raises:
            ValueError: Always raised when attempting to update an existing row.
        """
        if not self._state.adding or kwargs.get("force_update", False):
            raise ValueError("AuditEvent is append-only and cannot be modified.")
        super().save(*args, **kwargs)
