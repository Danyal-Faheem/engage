"""Models for campus events, attendee registrations, and check-in records."""

from __future__ import annotations

import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


class Event(models.Model):
    """Campus event hosted by an organization."""

    class Status(models.TextChoices):
        """Event lifecycle status choices."""

        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        CANCELLED = "cancelled", "Cancelled"

    class WaitlistMode(models.TextChoices):
        """What happens when a seat opens for someone on the waitlist."""

        AUTO = "auto", "Promote the next person automatically"
        OFFER = "offer", "Offer the spot and let the person claim it"

    class Audience(models.TextChoices):
        """Event target audience choices."""

        CAMPUS = "campus", "Campus"
        MEMBER = "member", "Organization members"

    class Category(models.TextChoices):
        """Event category classification choices."""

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
    waitlist_enabled = models.BooleanField(default=False)
    waitlist_mode = models.CharField(
        max_length=8,
        choices=WaitlistMode.choices,
        default=WaitlistMode.AUTO,
    )
    # Hours a waitlisted person has to claim an offered spot. Clamped to the start time.
    offer_hours = models.PositiveSmallIntegerField(
        default=24,
        validators=[MinValueValidator(1), MaxValueValidator(168)],
    )
    # Check-in PIN and room-code secret are Fernet tokens from engage.secret_store, blank when no
    # ENGAGE_SECRETS_KEY is configured. Read them through events.services, never directly.
    checkin_pin = models.CharField(max_length=255, blank=True)
    checkin_secret = models.CharField(max_length=255, blank=True)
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
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="events_event_ends_after_start",
            )
        ]

    def __str__(self) -> str:
        """Return the event title."""
        return self.title

    def clean(self) -> None:
        """Validate start, end, and timezone integrity.

        Raises:
            ValidationError: If timestamps are not timezone-aware, invalid, or backwards.
        """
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
        except (ValueError, OSError, KeyError, TypeError):
            errors["timezone"] = "Use a valid IANA timezone name."
        if errors:
            raise ValidationError(errors)


class Registration(models.Model):
    """Attendee registration for a campus event."""

    class Status(models.TextChoices):
        """Registration status choices."""

        REGISTERED = "registered", "Registered"
        CANCELLED = "cancelled", "Cancelled"
        WAITLISTED = "waitlisted", "Waitlisted"
        OFFERED = "offered", "Spot offered"

    # Rows in these statuses wait for a seat. They are live registrations for the unique
    # constraint, but they do not count as registered and get no check-in or pass.
    WAITING_STATUSES: frozenset[str] = frozenset({Status.WAITLISTED, Status.OFFERED})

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
    waitlisted_at = models.DateTimeField(null=True, blank=True)
    offer_expires_at = models.DateTimeField(null=True, blank=True)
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
        indexes = [
            models.Index(
                fields=("event", "status", "waitlisted_at"),
                name="events_reg_waitlist_idx",
            ),
            models.Index(
                fields=("status", "offer_expires_at"),
                name="events_reg_offer_expiry_idx",
            ),
        ]

    def __str__(self) -> str:
        """Return formatted event and registrant string."""
        return f"{self.event}: {self.user}"

    @property
    def is_active(self) -> bool:
        """Check whether the registration is active.

        Returns:
            True if status is registered, False otherwise.
        """
        return self.status == self.Status.REGISTERED


class Attendance(models.Model):
    """Attendee check-in and presence record for an event registration."""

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

    def __str__(self) -> str:
        """Return formatted representation of attendance record."""
        return f"Attendance for {self.registration}"

    @property
    def is_voided(self) -> bool:
        """Check whether check-in attendance was voided.

        Returns:
            True if voided, False otherwise.
        """
        return self.voided_at is not None

    @property
    def check_in_at(self) -> datetime | None:
        """Compatibility alias for checked_in_at.

        Returns:
            The checked_in_at timestamp or None.
        """
        return self.checked_in_at

    @check_in_at.setter
    def check_in_at(self, value: datetime | None) -> None:
        """Set the checked_in_at timestamp.

        Args:
            value: Timestamp to assign.
        """
        self.checked_in_at = value


class CheckInAttempt(models.Model):
    """Failed self-check-in PIN attempts by one attendee at one event."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="checkin_attempts")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="checkin_attempts",
    )
    failed_count = models.PositiveSmallIntegerField(default=0)
    window_start = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("event", "user"),
                name="events_checkinattempt_event_user_uniq",
            )
        ]

    def __str__(self) -> str:
        """Return formatted representation of the attempt counter."""
        return f"{self.user} at {self.event}"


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
        """Return formatted representation of context and event."""
        return f"{self.context}: {self.event}"


class CalendarFeedToken(models.Model):
    """User-scoped bearer token for subscribing to external iCalendar feeds."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="calendar_feed_tokens",
    )
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "id")
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(revoked_at__isnull=True),
                name="events_calendarfeedtoken_one_active_per_user",
            ),
        ]

    def __str__(self) -> str:
        """Return formatted representation of the calendar feed token."""
        return f"CalendarFeedToken for {self.user}"

    @property
    def is_active(self) -> bool:
        """Check whether the calendar feed token is active.

        Returns:
            True if not revoked, False otherwise.
        """
        return self.revoked_at is None
