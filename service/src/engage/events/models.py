"""Models for campus events, attendee registrations, and check-in records."""

from __future__ import annotations

import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator, MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from .recurrence import parse_rule, summarise, to_local


class RecordSource(models.TextChoices):
    """Where an event or a check-in was recorded."""

    ENGAGE = "engage", "Engage"
    IMPORTED = "imported", "Imported"


class Event(models.Model):
    """Campus event hosted by an organization."""

    class Status(models.TextChoices):
        """Event lifecycle status choices."""

        DRAFT = "draft", "Draft"
        PENDING_REVIEW = "pending_review", "Waiting for review"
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
    # An uploaded image of the hosting club. The event page and its list rows show it.
    cover = models.ForeignKey(
        "media.MediaAsset",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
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
    # An imported event is history from another system. Reports and feedback leave it out.
    source = models.CharField(
        max_length=16, choices=RecordSource.choices, default=RecordSource.ENGAGE, db_index=True
    )
    audience = models.CharField(max_length=16, choices=Audience.choices, default=Audience.CAMPUS)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    timezone = models.CharField(max_length=64, default="UTC")
    location = models.CharField(max_length=255, blank=True)
    # The join link of an online or hybrid event. Only registered people and managers see it.
    online_url = models.URLField(max_length=500, blank=True)
    # Plain-text notes on access and accommodations. The event page shows them.
    accessibility_notes = models.TextField(blank=True, validators=[MaxLengthValidator(1000)])
    free_food = models.BooleanField(default=False)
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
    # Repeating events. series_original_start is the instant the rule produced for this date and
    # never changes, so it identifies the occurrence. series_detached keeps series edits off it.
    series = models.ForeignKey(
        "EventSeries",
        on_delete=models.PROTECT,
        related_name="occurrences",
        null=True,
        blank=True,
    )
    series_original_start = models.DateTimeField(null=True, blank=True)
    series_detached = models.BooleanField(default=False)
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
            ),
            models.UniqueConstraint(
                fields=("series", "series_original_start"),
                name="events_event_series_start_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return the event title."""
        return self.title

    @property
    def cover_url(self) -> str | None:
        """Return the URL of the event's cover image.

        Returns:
            The ``/media/`` (or storage) URL of the cover, or None when the event has no cover.
        """
        if self.cover_id is None:
            return None
        return self.cover.url if self.cover is not None else None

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


class EventSeries(models.Model):
    """Rule and template behind a repeating event. Every date is a normal Event row."""

    class Status(models.TextChoices):
        """Series lifecycle status choices."""

        ACTIVE = "active", "Active"
        CANCELLED = "cancelled", "Cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="event_series",
    )
    # Shared by every date: a date made from the series takes this cover.
    cover = models.ForeignKey(
        "media.MediaAsset",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_event_series",
    )
    # Canonical RFC 5545 subset, written by recurrence.SeriesRule.
    rrule = models.CharField(max_length=255)
    timezone = models.CharField(max_length=64, default="UTC")
    # The first occurrence's start instant. Its wall-clock time is read in ``timezone``.
    dtstart_local = models.DateTimeField()
    duration = models.DurationField()
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    category = models.CharField(
        max_length=32,
        choices=Event.Category.choices,
        default=Event.Category.WORKSHOP,
        blank=True,
    )
    audience = models.CharField(
        max_length=16, choices=Event.Audience.choices, default=Event.Audience.CAMPUS
    )
    location = models.CharField(max_length=255, blank=True)
    # Shared details, copied to every date like the location.
    online_url = models.URLField(max_length=500, blank=True)
    accessibility_notes = models.TextField(blank=True, validators=[MaxLengthValidator(1000)])
    free_food = models.BooleanField(default=False)
    capacity = models.PositiveIntegerField(null=True, blank=True)
    waitlist_enabled = models.BooleanField(default=False)
    waitlist_mode = models.CharField(
        max_length=8,
        choices=Event.WaitlistMode.choices,
        default=Event.WaitlistMode.AUTO,
    )
    offer_hours = models.PositiveSmallIntegerField(
        default=24,
        validators=[MinValueValidator(1), MaxValueValidator(168)],
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    # Occurrences created after this moment start published. Null while the series is a draft.
    published_at = models.DateTimeField(null=True, blank=True)
    # Set when an officer published the series under approval. Dates created later then wait for
    # review too, so the background job cannot publish around the review.
    review_new_dates = models.BooleanField(default=False)
    # Every occurrence that starts at or before this instant has been created. Null when the rule
    # has no occurrences left to create, or when the series is cancelled.
    generated_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at", "id")
        indexes = [
            models.Index(
                fields=("status", "generated_until"),
                name="events_series_horizon_idx",
            ),
        ]

    def __str__(self) -> str:
        """Return the series title."""
        return self.title

    @property
    def summary(self) -> str:
        """Describe the pattern and time of day in plain words, such as "Every Tuesday, 6–7 pm".

        Returns:
            The server-side summary shown to people, in the series' own zone.
        """
        local_start = to_local(self.dtstart_local, ZoneInfo(self.timezone))
        return summarise(parse_rule(self.rrule), local_start, self.duration)


class EventReview(models.Model):
    """A staff decision on an event that waited for review: approved, or changes requested."""

    class Decision(models.TextChoices):
        """Outcomes a reviewer can record."""

        APPROVED = "approved", "Approved"
        CHANGES_REQUESTED = "changes_requested", "Changes requested"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="reviews")
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="event_reviews",
    )
    decision = models.CharField(max_length=24, choices=Decision.choices)
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")

    def __str__(self) -> str:
        """Return the event title and the decision taken."""
        return f"{self.event}: {self.get_decision_display()}"


class EventHost(models.Model):
    """An organization that co-hosts an event alongside the club that owns it."""

    class Role(models.TextChoices):
        """Roles another organization can have on an event."""

        CO_HOST = "co_host", "Co-host"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="hosts")
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="co_hosted_events",
    )
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.CO_HOST)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("event", "organization"),
                name="events_eventhost_event_org_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return the co-hosting organization and the event."""
        return f"{self.organization} co-hosts {self.event}"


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
    # An imported check-in was not verified by Engage. Badges and LMS grades leave it out.
    source = models.CharField(
        max_length=16, choices=RecordSource.choices, default=RecordSource.ENGAGE
    )
    checked_in_at = models.DateTimeField(null=True, blank=True)
    # The file of an import did not say when the person came, so this is the start of the event.
    time_is_assumed = models.BooleanField(default=False)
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
    # Fernet copy of the raw token, so the link can be shown again. Blank for tokens made before
    # this field, and for tokens made without ENGAGE_SECRETS_KEY. Read via events.services only.
    token_encrypted = models.CharField(max_length=255, blank=True, default="")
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


class EventInterest(models.Model):
    """A student's "Interested" bookmark on an event. It is not an RSVP.

    It sends a notice only when the event is cancelled or its time or place changes.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="event_interests",
    )
    event = models.ForeignKey(
        Event,
        on_delete=models.CASCADE,
        related_name="interests",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("user", "event"),
                name="events_eventinterest_user_event_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return the user and the event they marked interested."""
        return f"{self.user} is interested in {self.event}"


class EventQuestion(models.Model):
    """A question attendees answer when they RSVP, or an agreement they accept (a waiver)."""

    class Kind(models.TextChoices):
        """Answer shapes an event question can take."""

        SHORT_TEXT = "short_text", "Short text"
        LONG_TEXT = "long_text", "Long text"
        SINGLE_CHOICE = "single_choice", "One choice"
        MULTI_CHOICE = "multi_choice", "Several choices"
        CHECKBOX_ACK = "checkbox_ack", "Agreement checkbox"

    # Kinds whose answer is picked from ``options``.
    CHOICE_KINDS: frozenset[str] = frozenset({Kind.SINGLE_CHOICE, Kind.MULTI_CHOICE})

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="questions")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    label = models.CharField(max_length=300)
    # For a waiver (checkbox_ack), the agreement text the attendee reads before ticking the box.
    help_text = models.TextField(blank=True)
    options = models.JSONField(default=list, blank=True)
    required = models.BooleanField(default=False)
    sort = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("sort", "created_at", "id")

    def __str__(self) -> str:
        """Return the question label."""
        return self.label


class RegistrationAnswer(models.Model):
    """One attendee's answer to one event question, given when they RSVP."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    registration = models.ForeignKey(
        Registration,
        on_delete=models.CASCADE,
        related_name="answers",
    )
    question = models.ForeignKey(
        EventQuestion,
        on_delete=models.PROTECT,
        related_name="answers",
    )
    # Text, a choice, a list of choices, or a boolean, depending on the question kind.
    value = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("registration", "question"),
                name="events_registrationanswer_reg_question_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return the registration and question the answer belongs to."""
        return f"Answer to {self.question} from {self.registration.user}"
