"""Database models for durable outbound email delivery and in-app notifications."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class NotificationKind(models.TextChoices):
    """Notification kinds shared by the in-app inbox, email and preferences."""

    MEMBERSHIP_UPDATE = "membership_update", "Club membership changes"
    OFFICER_APPOINTED = "officer_appointed", "Officer appointments"
    OFFICER_TERM_ENDED = "officer_term_ended", "Officer terms that end"
    EVENT_UPDATED = "event_updated", "Time, place or join link changes to events you are going to"
    EVENT_CANCELLED = "event_cancelled", "Event cancellations"
    INTERESTED_EVENT_CHANGED = (
        "interested_event_changed",
        "Changes to events you marked interested",
    )
    REGISTRATION_CONFIRMED = "registration_confirmed", "Event registration confirmations"
    REGISTRATION_CANCELLED = "registration_cancelled", "Event registration cancellations"
    REMINDER_24H = "reminder_24h", "Reminders one day before an event"
    REMINDER_1H = "reminder_1h", "Reminders one hour before an event"
    NEW_EVENT = "new_event", "New events from clubs you belong to or follow"
    EVENT_REVIEW = "event_review", "Decisions on events you submitted for review"
    WAITLIST_PROMOTED = "waitlist_promoted", "A place opened for you from a waitlist"
    WAITLIST_OFFER = "waitlist_offer", "A spot is offered to you from a waitlist"
    ANNOUNCEMENT = "announcement", "Updates from clubs and course spaces you belong to"
    CLUB_APPLICATION = "club_application", "Club applications, founder requests and their decisions"
    CLUB_RENEWAL = "club_renewal", "Club renewal openings and decisions"
    BADGE_AWARDED = "badge_awarded", "Badges you earn"
    REPORT_OUTCOME = "report_outcome", "Outcomes of content reports you filed"


class ReminderOffset(models.TextChoices):
    """How long before an event start a reminder is sent."""

    H24 = "24h", "24 hours"
    H1 = "1h", "1 hour"


class OutboundEmail(models.Model):
    """Durable email outbox row processed by the Engage background worker."""

    class Status(models.TextChoices):
        """Delivery lifecycle states for an outbound email."""

        QUEUED = "queued", "Queued"
        HELD = "held", "Held until staff review ends"
        RUNNING = "running", "Running"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    to = models.EmailField(max_length=254)
    subject = models.CharField(max_length=255)
    text = models.TextField()
    html = models.TextField(blank=True, default="")
    # Extra message headers, e.g. List-Unsubscribe. The unsubscribe token is a capability, so
    # the admin excludes this field.
    headers = models.JSONField(default=dict, blank=True)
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


class Notification(models.Model):
    """One in-app inbox item for a user. Title and body are plain text."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    kind = models.CharField(max_length=64, choices=NotificationKind.choices)
    title = models.CharField(max_length=255)
    body = models.TextField(blank=True, default="")
    url = models.CharField(max_length=255, blank=True, default="")
    organization = models.ForeignKey(
        "organizations.Organization",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    event = models.ForeignKey(
        "events.Event",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    # Removing an announcement deletes its inbox rows, so CASCADE never leaves a stale item behind.
    announcement = models.ForeignKey(
        "organizations.Announcement",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="+",
    )
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("-created_at", "id")
        indexes = [
            models.Index(
                fields=("user", "read_at", "created_at"),
                name="notif_inbox_user_read_idx",
            ),
        ]

    def __str__(self) -> str:
        """Return the kind and id without the title or body."""
        return f"{self.kind} [{self.id}]"


class NotificationPreference(models.Model):
    """A user's channel choice for one kind. Rows exist only where the user changed a default."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notification_preferences",
    )
    kind = models.CharField(max_length=64, choices=NotificationKind.choices)
    email = models.BooleanField(default=True)
    in_app = models.BooleanField(default=True)
    # Only matters for a device with a PushSubscription, so the default is harmless otherwise.
    push = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("user", "kind"),
                name="notif_pref_user_kind_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return the kind and user id without any address."""
        return f"{self.kind} preference for user {self.user_id}"


class PushSubscription(models.Model):
    """One browser or installed app that allowed web push. The endpoint is a bearer capability."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="push_subscriptions",
    )
    # The push service's URL for this device. Anyone holding it can send to the device, so the
    # admin and the export leave it out. It is unique: a device that signs in as someone else moves.
    endpoint = models.CharField(max_length=2048, unique=True)
    p256dh = models.CharField(max_length=255)
    auth = models.CharField(max_length=64)
    user_agent = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    last_success_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("created_at", "pk")

    def __str__(self) -> str:
        """Return the id and owner without the endpoint or keys."""
        return f"push subscription [{self.id}] for user {self.user_id}"


class ReminderDispatch(models.Model):
    """Record that a reminder was sent for one registration and offset. Unique per pair."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    registration = models.ForeignKey(
        "events.Registration",
        on_delete=models.CASCADE,
        related_name="reminder_dispatches",
    )
    offset = models.CharField(max_length=8, choices=ReminderOffset.choices)
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("registration", "offset"),
                name="notif_reminder_reg_offset_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return the offset and registration id."""
        return f"reminder {self.offset} for registration {self.registration_id}"
