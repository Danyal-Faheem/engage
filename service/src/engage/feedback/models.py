"""Database model for a student's rating of an event they checked in to."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.core.validators import MaxLengthValidator, MaxValueValidator, MinValueValidator
from django.db import models

from engage.events.models import Event

COMMENT_MAX = 500


class EventFeedback(models.Model):
    """One student's rating and optional comment on one event, one row per person and event.

    Officers see only an anonymous summary. Staff can read rows in the Django admin, where they can
    also delete an abusive comment. Erasing the student deletes the row.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event = models.ForeignKey(
        Event,
        on_delete=models.CASCADE,
        related_name="feedback",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="event_feedback",
    )
    rating = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)],
    )
    comment = models.TextField(blank=True, validators=[MaxLengthValidator(COMMENT_MAX)])
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("event", "user"),
                name="feedback_eventfeedback_event_user_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(rating__gte=1, rating__lte=5),
                name="feedback_eventfeedback_rating_range",
            ),
        ]

    def __str__(self) -> str:
        """Return the event and rating without the person or the comment."""
        return f"Feedback {self.rating} for event {self.event_id}"
