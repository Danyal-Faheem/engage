from __future__ import annotations

import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class Event(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        CANCELLED = "cancelled", "Cancelled"

    class Audience(models.TextChoices):
        CAMPUS = "campus", "Campus"
        MEMBER = "member", "Organization members"

    class Category(models.TextChoices):
        WORKSHOP = "workshop", "Workshop"
        SOCIAL = "social", "Social"
        SPEAKER = "speaker", "Speaker"
        COMPETITION = "competition", "Competition"
        MEETING = "meeting", "Meeting"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="events",
    )
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    category = models.CharField(
        max_length=32,
        choices=Category.choices,
        default=Category.WORKSHOP,
        blank=True,
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    audience = models.CharField(max_length=16, choices=Audience.choices, default=Audience.CAMPUS)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    timezone = models.CharField(max_length=64, default="UTC")
    location = models.CharField(max_length=255, blank=True)
    capacity = models.PositiveIntegerField(null=True, blank=True)
    checkin_pin = models.CharField(max_length=10, blank=True)
    calendar_sequence = models.PositiveIntegerField(default=0)
    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_events",
    )
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="cancelled_events",
        null=True,
        blank=True,
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("starts_at", "title", "id")

    def __str__(self) -> str:
        return self.title

    def clean(self) -> None:
        errors: dict[str, str] = {}
        if self.starts_at is None or not timezone.is_aware(self.starts_at):
            errors["starts_at"] = "Event start must include a timezone."
        if self.ends_at is None or not timezone.is_aware(self.ends_at):
            errors["ends_at"] = "Event end must include a timezone."
        if (
            self.starts_at is not None
            and self.ends_at is not None
            and timezone.is_aware(self.starts_at)
            and timezone.is_aware(self.ends_at)
        ):
            if self.ends_at <= self.starts_at:
                errors["ends_at"] = "Event end must be after its start."
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, TypeError):
            errors["timezone"] = "Use a valid IANA timezone name."
        if errors:
            raise ValidationError(errors)


class Registration(models.Model):
    class Status(models.TextChoices):
        REGISTERED = "registered", "Registered"
        CANCELLED = "cancelled", "Cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event = models.ForeignKey(Event, on_delete=models.PROTECT, related_name="registrations")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="event_registrations",
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.REGISTERED)
    registered_at = models.DateTimeField(auto_now_add=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="cancelled_registrations",
        null=True,
        blank=True,
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("event__starts_at", "user__display_name", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("event", "user"),
                name="events_registration_event_user_uniq",
            )
        ]

    def __str__(self) -> str:
        return f"{self.event}: {self.user}"

    @property
    def is_active(self) -> bool:
        return self.status == self.Status.REGISTERED


class Attendance(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    registration = models.OneToOneField(
        Registration,
        on_delete=models.PROTECT,
        related_name="attendance",
    )
    checked_in_at = models.DateTimeField(null=True, blank=True)
    checked_in_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="attendance_check_ins",
        null=True,
        blank=True,
    )
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="voided_attendance",
        null=True,
        blank=True,
    )
    restored_at = models.DateTimeField(null=True, blank=True)
    restored_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="restored_attendance",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-checked_in_at", "id")

    @property
    def is_voided(self) -> bool:
        return self.voided_at is not None

    @property
    def check_in_at(self):
        """Compatibility alias for callers that use the noun form."""

        return self.checked_in_at

    @check_in_at.setter
    def check_in_at(self, value):
        self.checked_in_at = value


class ContextEvent(models.Model):
    """Explicit discovery association between an LTI context and an event."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    context = models.ForeignKey(
        "lti.LTIContext",
        on_delete=models.PROTECT,
        related_name="event_associations",
    )
    event = models.ForeignKey(Event, on_delete=models.PROTECT, related_name="context_associations")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_context_events",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("context", "event"),
                name="events_context_event_uniq",
            )
        ]

    def __str__(self) -> str:
        return f"{self.context}: {self.event}"
