"""Database model for member reports of updates, events and clubs."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

REPORT_DETAILS_MAX_LENGTH = 1000
REPORT_NOTE_MAX_LENGTH = 500


class ContentReport(models.Model):
    """One member's report of an update, event or club, until campus staff handle it.

    The target is a plain UUID, because it can be any of three models. Handled reports stay on
    file so staff keep a record. Erasing the reporter clears the link and the details text.
    """

    class TargetType(models.TextChoices):
        """What a report is about."""

        ANNOUNCEMENT = "announcement", "Update"
        EVENT = "event", "Event"
        ORGANIZATION = "organization", "Club or course space"

    class Reason(models.TextChoices):
        """Why a member reported something."""

        SPAM = "spam", "Spam"
        HARASSMENT = "harassment", "Harassment"
        INAPPROPRIATE = "inappropriate", "Inappropriate"
        OTHER = "other", "Something else"

    class Status(models.TextChoices):
        """Where a report is in its life."""

        OPEN = "open", "Open"
        ACTIONED = "actioned", "Actioned"
        DISMISSED = "dismissed", "Dismissed"

    class ResolveAction(models.TextChoices):
        """What campus staff can do with the open reports on one item."""

        DISMISS = "dismiss", "Dismiss the reports"
        REMOVE_CONTENT = "remove_content", "Remove the content"
        ACTIONED = "actioned", "Mark as actioned"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="content_reports",
    )
    target_type = models.CharField(max_length=16, choices=TargetType.choices)
    target_id = models.UUIDField()
    reason = models.CharField(max_length=16, choices=Reason.choices)
    details = models.CharField(max_length=REPORT_DETAILS_MAX_LENGTH, blank=True, default="")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="content_reports_handled",
    )
    handled_at = models.DateTimeField(null=True, blank=True)
    outcome_note = models.CharField(max_length=REPORT_NOTE_MAX_LENGTH, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("-created_at", "-id")
        constraints = [
            # A member has at most one open report per item. Handled reports do not count.
            models.UniqueConstraint(
                fields=("reporter", "target_type", "target_id"),
                condition=Q(status="open"),
                name="moderation_one_open_report",
            ),
        ]
        indexes = [
            models.Index(
                fields=("status", "target_type", "target_id"),
                name="moderation_open_target_idx",
            ),
        ]

    def __str__(self) -> str:
        """Return the target type and id, without the details text."""
        return f"{self.target_type} {self.target_id} [{self.pk}]"
