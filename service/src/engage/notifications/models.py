"""Database models for durable outbound email delivery."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class OutboundEmail(models.Model):
    """Durable email outbox row processed by the Engage background worker."""

    class Status(models.TextChoices):
        """Delivery lifecycle states for an outbound email."""

        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    to = models.EmailField(max_length=254)
    subject = models.CharField(max_length=255)
    text = models.TextField()
    html = models.TextField(blank=True, default="")
    kind = models.CharField(max_length=64, blank=True, default="", db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="outbound_emails",
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.QUEUED,
    )
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveIntegerField(default=5)
    not_before = models.DateTimeField(default=timezone.now, db_index=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    claimed_by = models.CharField(max_length=128, blank=True, default="")
    sent_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=64, blank=True, default="")
    dedupe_key = models.CharField(max_length=255, null=True, blank=True)  # noqa: DJ001
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("not_before", "created_at", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=["dedupe_key"],
                condition=models.Q(dedupe_key__isnull=False),
                name="notifications_outboundemail_dedupe_key_uniq",
            ),
        ]
        indexes = [
            models.Index(
                fields=("status", "not_before", "created_at"),
                name="notif_email_status_due_idx",
            ),
            models.Index(
                fields=("status", "claimed_at"),
                name="notif_email_status_claim_idx",
            ),
        ]

    def __str__(self) -> str:
        """Return a safe summary string without recipient PII or message body."""
        return f"{self.kind or 'email'} ({self.status}) [{self.id}]"
