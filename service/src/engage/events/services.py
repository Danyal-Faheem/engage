"""Services for campus events, attendance management, check-in, and LTI discovery."""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import URLValidator
from django.db import models, transaction
from django.db.models import Count, Exists, Max, OuterRef, Q, QuerySet, Subquery, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from engage import secret_store
from engage.accounts.models import User
from engage.accounts.services import lock_user_for_write
from engage.audit.services import record
from engage.integrations.models import WebhookEventType
from engage.integrations.services import emit_webhook_event
from engage.jobs.services import enqueue
from engage.lti.ags import enqueue_attendance_score_sync
from engage.lti.models import AgsScoreJob, LaunchGrant, LTIContext
from engage.lti.services import has_elevated_role, launch_grant_is_valid_for_context
from engage.media.models import MediaAsset
from engage.media.references import is_referenced
from engage.notifications.models import Notification, NotificationKind, ReminderDispatch
from engage.notifications.services import notify, notify_many, notify_queryset
from engage.organizations.models import Follow, Membership, Organization
from engage.organizations.services import (
    _is_staff,
    can_manage_organization,
    officer_organization_ids,
    organization_is_visible_to,
)
from engage.secret_store import SecretStoreError

from . import checkin
from .models import (
    Attendance,
    CalendarFeedToken,
    CheckInAttempt,
    ContextEvent,
    Event,
    EventHost,
    EventInterest,
    EventQuestion,
    EventReview,
    EventSeries,
    RecordSource,
    Registration,
    RegistrationAnswer,
)
from .recurrence import (
    RecurrenceError,
    SeriesRule,
    check_start,
    local_occurrences,
    parse_rule,
    to_instant,
    to_local,
    upcoming_horizon,
)

logger = logging.getLogger(__name__)

CALENDAR_FIELDS = {
    "title",
    "description",
    "starts_at",
    "ends_at",
    "timezone",
    "location",
    "audience",
    "capacity",
    "status",
    "category",
}

# Refusal for an interest write from a closed account. The User row decides it, under its lock.
_INTEREST_CLOSED_REFUSAL = "This account is closed. Erased or inactive users cannot save events."

# Background job that tells a club's members about a newly published event.
NEW_EVENT_FANOUT_JOB = "event.new_fanout"

# When an event happens. A change to any of these is kept in the audit log.
SCHEDULE_FIELDS = ("starts_at", "ends_at", "timezone")
# Changes attendees need to act on. Only these notify registrants. Other calendar fields do not.
SCHEDULE_OR_PLACE_FIELDS = frozenset({*SCHEDULE_FIELDS, "location"})

# Waitlist settings. Editing them does not change what attendees see in the calendar.
WAITLIST_FIELDS = frozenset({"waitlist_enabled", "waitlist_mode", "offer_hours"})
WAITLIST_OFFER_BATCH_SIZE = 200
# Event details for the event page. They never reach the calendar, webhooks or the public API.
# Only a change to the join link notifies registrants, as a time or place change does.
DETAIL_FIELDS = frozenset({"online_url", "accessibility_notes", "free_food"})
ONLINE_URL_MESSAGE = "Use a link that starts with https://."
_LIVE_STATUSES: tuple[str, ...] = (
    Registration.Status.REGISTERED,
    *Registration.WAITING_STATUSES,
)


# Frontend keypad length mirrors this in frontend/src/lib/checkin.ts; change both together.
CHECKIN_PIN_LENGTH = 6
UPCOMING_EVENT_REFUSAL = "Create upcoming events in Engage so members are notified."
# Reports, badges and feedback leave an imported event out, so it stays in the past.
IMPORTED_EVENT_REFUSAL = (
    "This event was imported from another system, so it cannot end in the future. Create a new "
    "event instead."
)

# What an officer sees when no usable ENGAGE_SECRETS_KEY is set on the server.
CHECKIN_KEY_NEEDS_ADMIN = (
    "Check-in codes cannot be made yet. An administrator must set a valid ENGAGE_SECRETS_KEY "
    "on the server, then try again."
)


def _new_checkin_pin() -> str:
    """Generate a random check-in PIN of CHECKIN_PIN_LENGTH digits.

    Returns:
        Zero-padded PIN string.
    """
    return f"{secrets.randbelow(10**CHECKIN_PIN_LENGTH):0{CHECKIN_PIN_LENGTH}d}"


def _new_checkin_secret() -> str:
    """Generate a room-code secret, base64-encoded so it can be encrypted as text.

    Returns:
        URL-safe base64 of random bytes.
    """
    return base64.urlsafe_b64encode(checkin.new_secret()).decode("ascii")


def _seal_checkin_value(plain: str) -> str:
    """Encrypt a check-in value for a new event, or leave it blank when no usable key is set.

    Plaintext is never stored as a fallback. An event created without a key has a blank PIN and
    secret, which refuses check-in until an officer generates them with the key in place.

    Args:
        plain: The value to encrypt.

    Returns:
        The Fernet token, or "" when ENGAGE_SECRETS_KEY is missing or invalid.
    """
    try:
        return secret_store.encrypt(plain)
    except SecretStoreError as err:
        logger.warning("Check-in PIN and code secret left blank for a new event: %s", err.code)
        return ""


def new_checkin_secret_token() -> str:
    """Create an encrypted room-code secret that must be stored, for seed data and rotation.

    Returns:
        The Fernet token of a new random secret.

    Raises:
        ValidationError: If ENGAGE_SECRETS_KEY is missing or invalid.
    """
    return seal_checkin_value(_new_checkin_secret())


def seal_checkin_value(plain: str) -> str:
    """Encrypt a PIN or room-code secret that the event must keep.

    Args:
        plain: The value to encrypt.

    Returns:
        The Fernet token.

    Raises:
        ValidationError: If ENGAGE_SECRETS_KEY is missing or invalid.
    """
    try:
        return secret_store.encrypt(plain)
    except SecretStoreError:
        raise ValidationError(CHECKIN_KEY_NEEDS_ADMIN) from None


def _open_checkin_value(event: Event, token: str) -> str:
    """Decrypt a stored check-in value, returning "" when it is absent or unreadable.

    Args:
        event: Event the value belongs to; only its id is logged.
        token: Stored Fernet token, possibly blank.

    Returns:
        The plaintext, or "" so the caller refuses instead of failing.
    """
    if not token:
        return ""
    try:
        return secret_store.decrypt(token)
    except SecretStoreError as err:
        logger.warning("Check-in value unavailable for event %s: %s", event.pk, err.code)
        return ""


def revealed_checkin_pin(event: Event) -> str:
    """Return an event's check-in PIN for a manager to display.

    Args:
        event: Target Event.

    Returns:
        The six-digit PIN, or "" when none is stored or it cannot be decrypted.
    """
    return _open_checkin_value(event, event.checkin_pin)


def _checkin_secret_bytes(event: Event) -> bytes:
    """Return an event's decrypted room-code secret.

    Args:
        event: Target Event.

    Returns:
        The secret bytes, or b"" when none is stored or it cannot be decrypted.
    """
    text = _open_checkin_value(event, event.checkin_secret)
    if not text:
        return b""
    try:
        return base64.urlsafe_b64decode(text.encode("ascii"))
    except ValueError:
        return b""


def _event_webhook_data(event: Event) -> dict[str, Any]:
    """Return the public fields of an event that a webhook delivery carries.

    Args:
        event: The event that changed.

    Returns:
        JSON-serializable ids, status and schedule of the event.
    """
    return {
        "id": str(event.pk),
        "organization_id": str(event.organization_id),
        "title": event.title,
        "status": event.status,
        "audience": event.audience,
        "starts_at": event.starts_at.isoformat(),
        "ends_at": event.ends_at.isoformat(),
    }


def _publicly_visible_event(event_id: UUID) -> bool:
    """Say whether the anonymous public can see a published event, as the public API shows it.

    This is the rule of ``visible_events_for`` for an anonymous visitor, narrowed to events of
    clubs, so that a webhook never carries what a token could not read.

    Args:
        event_id: The event to check.

    Returns:
        True when the event is published, for campus, and hosted by a listed, active club.
    """
    return (
        visible_events_for(AnonymousUser())
        .filter(pk=event_id, organization__kind=Organization.Kind.CLUB)
        .exists()
    )


def _listed_club_event(event: Event) -> bool:
    """Say whether an event's audience and host are public, whatever the event's status is.

    A cancelled event is no longer visible to the public, but its cancellation is still news to a
    receiver that was told about the publish. So this checks what makes an event public, not its
    status.

    Args:
        event: The saved event, with its organization.

    Returns:
        True when the event is for campus, and its host is a listed, active club.
    """
    organization = event.organization
    return (
        event.audience == Event.Audience.CAMPUS
        and organization.kind == Organization.Kind.CLUB
        and organization.visibility == Organization.Visibility.LISTED
        and organization.status == Organization.Status.ACTIVE
    )


def _announce_event_change(event: Event, old_status: str, *, calendar_changed: bool) -> None:
    """Queue the webhook for a change to an event's public state, once the change commits.

    A publish, a cancellation and an edit to a live event are announced. Edits to drafts and to
    events waiting for review are not, because nothing public has changed. Nothing is announced
    for an event that the public could not see.

    Args:
        event: The saved event.
        old_status: The status before this change.
        calendar_changed: Whether a calendar field changed.
    """
    if event.status == Event.Status.PUBLISHED and old_status != Event.Status.PUBLISHED:
        announced = WebhookEventType.EVENT_PUBLISHED
    elif event.status == Event.Status.CANCELLED and old_status == Event.Status.PUBLISHED:
        announced = WebhookEventType.EVENT_CANCELLED
    elif event.status == Event.Status.PUBLISHED and calendar_changed:
        announced = WebhookEventType.EVENT_UPDATED
    else:
        return
    if announced == WebhookEventType.EVENT_CANCELLED:
        if not _listed_club_event(event):
            return
    elif not _publicly_visible_event(event.pk):
        return
    emit_webhook_event(announced, object_id=str(event.pk), data=_event_webhook_data(event))


def _announce_registration(registration: Registration, event_type: str) -> None:
    """Queue the webhook for a registration that was created or cancelled.

    The payload carries the user id only, never the person's name or email. Nothing is queued for
    an event the public cannot see.

    Args:
        registration: The saved registration.
        event_type: ``registration.created`` or ``registration.cancelled``.
    """
    if not _publicly_visible_event(registration.event_id):
        return
    emit_webhook_event(
        event_type,
        object_id=str(registration.pk),
        data={
            "id": str(registration.pk),
            "event_id": str(registration.event_id),
            "user_id": str(registration.user_id),
            "status": registration.status,
        },
    )


def _announce_attendance(
    attendance: Attendance,
    *,
    event_id: UUID,
    user_id: UUID,
    event_type: str,
) -> None:
    """Queue the webhook for an attendance record that was recorded or voided.

    Nothing is queued for an event the public cannot see.

    Args:
        attendance: The saved attendance record.
        event_id: The event the attendance belongs to.
        user_id: The attendee's user id.
        event_type: ``attendance.recorded`` or ``attendance.voided``.
    """
    if not _publicly_visible_event(event_id):
        return
    emit_webhook_event(
        event_type,
        object_id=str(attendance.pk),
        data={
            "id": str(attendance.pk),
            "event_id": str(event_id),
            "registration_id": str(attendance.registration_id),
            "user_id": str(user_id),
        },
    )


def _enqueue_new_event_fanout(actor: User, event: Event, *, once_per_series: bool = False) -> None:
    """Queue the new-event notice for the hosting club's members, for the background worker.

    The job row commits with the publish, so the notice exists exactly when the event does. The
    dedupe key makes the notice go out once per event, however often it is published again.

    Args:
        actor: User who published the event. Left out of the notice.
        event: The newly published Event.
        once_per_series: When True, a repeating event's dates share one notice, so members hear
            about the series once, from the first date approved.
    """
    dedupe_key = f"event-published:{event.pk}"
    if once_per_series and event.series_id is not None:
        dedupe_key = f"event-published:series:{event.series_id}"
    enqueue(
        NEW_EVENT_FANOUT_JOB,
        {"event_id": str(event.pk), "actor_id": str(actor.pk)},
        dedupe_key=dedupe_key,
    )


def _followers_hear_about(event: Event) -> bool:
    """Decide whether a club's followers, who are not members, may hear about an event.

    A follower can see the event only when it is open to campus and the club is listed and
    active, so a members-only event or an unlisted or archived club reaches its members alone.

    Args:
        event: The published event, with its organization loaded.

    Returns:
        True when followers are among the recipients.
    """
    organization = event.organization
    return (
        event.audience == Event.Audience.CAMPUS
        and organization.visibility == Organization.Visibility.LISTED
        and organization.status == Organization.Status.ACTIVE
    )


def deliver_new_event_fanout(payload: dict[str, Any]) -> None:
    """Background handler: tell the club's members and followers that an event was published.

    Members and followers are read when the job runs, so someone who left or unfollowed in the
    meantime gets nothing. A user who both belongs to and follows the club is notified once. The
    notice is skipped when the event was cancelled, moved back to draft, or deleted first.

    Args:
        payload: ``event_id`` and ``actor_id`` strings written by ``_enqueue_new_event_fanout``.
    """
    raw_id = payload.get("event_id")
    if not isinstance(raw_id, str):
        return
    event = Event.objects.select_related("organization").filter(pk=raw_id).first()
    if event is None or event.status != Event.Status.PUBLISHED:
        return
    organization = event.organization
    audience = Q(
        pk__in=Membership.objects.filter(
            organization=organization, state=Membership.State.ACTIVE
        ).values("user_id")
    )
    if _followers_hear_about(event):
        # Co-host members hear about the event only where followers do: a campus event of a
        # listed, active host. A members-only or unlisted host's event stays with its own members.
        co_hosts = EventHost.objects.filter(
            event=event, organization__status=Organization.Status.ACTIVE
        ).values("organization_id")
        audience |= Q(
            pk__in=Membership.objects.filter(
                organization_id__in=co_hosts, state=Membership.State.ACTIVE
            ).values("user_id")
        )
    if _followers_hear_about(event):
        audience |= Q(pk__in=Follow.objects.filter(organization=organization).values("user_id"))
    recipients = User.objects.filter(
        audience,
        is_active=True,
        deleted_at__isnull=True,
    )
    actor_id = payload.get("actor_id")
    if actor_id:
        recipients = recipients.exclude(pk=actor_id)
    # A re-run after a hung job skips people already told. Their emails are deduplicated below.
    recipients = recipients.exclude(
        pk__in=Notification.objects.filter(event=event, kind=NotificationKind.NEW_EVENT).values(
            "user_id"
        )
    )
    with transaction.atomic():
        notify_queryset(
            recipients,
            NotificationKind.NEW_EVENT,
            title=f"New event from {organization.name}: {event.title}",
            body=f"{event.title} ({event.starts_at.isoformat()}).",
            url=f"/events/{event.pk}",
            organization=organization,
            event=event,
            email_subject=f"{organization.name}: new event",
            email_body=f"{event.title} ({event.starts_at.isoformat()}).",
            email_dedupe_prefix=f"event-new:{event.pk}:",
        )


def _notify_event_updated(event: Event, reason: Literal["time_or_place", "join_link"]) -> None:
    """Tell active registrants that a published event's time, place or join link changed.

    People who marked the event Interested hear about a time or place change only. A new join
    link is not news for them, so it sends them nothing.

    Args:
        event: The published Event after the change, with its organization loaded.
        reason: ``time_or_place`` for a new time or place, or ``join_link`` for a new join link.
            Each reason has its own notice. The link itself never goes out in a notice.
    """
    users = [
        registration.user
        for registration in Registration.objects.select_related("user").filter(
            event=event, status=Registration.Status.REGISTERED
        )
    ]
    if reason == "join_link":
        title = f"New join link: {event.title}"
        body = f"{event.title} has a new join link. Check the event page."
        email_subject = f"{event.title}: new join link"
        email_body = f"{event.title} ({event.starts_at.isoformat()}) — has a new join link."
    else:
        title = f"Time or place changed: {event.title}"
        body = f"{event.title} has a new time or place. Check the event page for details."
        email_subject = f"{event.title}: time or place changed"
        email_body = f"{event.title} ({event.starts_at.isoformat()}) — time or place changed."
    notify_many(
        users,
        NotificationKind.EVENT_UPDATED,
        title=title,
        body=body,
        url=f"/events/{event.pk}",
        organization=event.organization,
        event=event,
        email_subject=email_subject,
        email_body=email_body,
    )
    if reason == "time_or_place":
        _notify_interested(event, cancelled=False, already_told={user.pk for user in users})


def _notify_interested(event: Event, *, cancelled: bool, already_told: Collection[UUID]) -> None:
    """Tell people who marked the event Interested that it was cancelled or moved.

    Runs in the caller's transaction, for a published event only: a draft never gets a
    notice. Recipients are active accounts with an Interested mark on the event, except
    anyone already in ``already_told`` and anyone holding a seat. Waitlisted and offered people
    still hear about a time or place change, because the registrant notice does not reach them.

    A members-only event, or one whose hosting club is not listed, reaches only active members
    of the hosting club, the same people ``visible_events_for`` lets see it. A time or place
    change sends nothing once the hosting club is no longer active. Nothing is sent once the
    event has ended, so cancelling a past event tells no one who marked it interested.

    Args:
        event: The event after the change. Its status is cancelled when ``cancelled`` is set.
        cancelled: True for a cancellation, False for a time or place change.
        already_told: User ids that already got a notice about this change. A cancellation
            passes every live registrant here, since each one was told it was cancelled.
    """
    if event.ends_at < timezone.now():
        return
    organization = event.organization
    if not cancelled and organization.status != Organization.Status.ACTIVE:
        return
    live_registration = Registration.objects.filter(
        event=event, user=OuterRef("pk"), status=Registration.Status.REGISTERED
    )
    recipients = (
        User.objects.filter(
            event_interests__event=event,
            is_active=True,
            deleted_at__isnull=True,
        )
        .exclude(pk__in=already_told)
        .filter(~Exists(live_registration))
    )
    if (
        event.audience == Event.Audience.MEMBER
        or organization.visibility != Organization.Visibility.LISTED
    ):
        recipients = recipients.filter(
            pk__in=Membership.objects.filter(
                organization_id=event.organization_id,
                state=Membership.State.ACTIVE,
            ).values("user_id")
        )
    if cancelled:
        local_date = event.starts_at.astimezone(_event_zone(event)).strftime("%a %d %b %Y")
        notify_queryset(
            recipients,
            NotificationKind.INTERESTED_EVENT_CHANGED,
            title=f"{event.title} has been cancelled",
            body=(
                "You marked this event interested. "
                f"{event.title} on {local_date} has been cancelled."
            ),
            # Not the event page: a cancelled event shows only to people with a registration.
            url="/events",
            organization=event.organization,
            event=event,
            email_subject=f"{event.title}: event cancelled",
        )
        return
    notify_queryset(
        recipients,
        NotificationKind.INTERESTED_EVENT_CHANGED,
        title=f"Time or place changed: {event.title}",
        body=(
            "You marked this event interested. It has a new time or place. Check the event page."
        ),
        url=f"/events/{event.pk}",
        organization=event.organization,
        event=event,
        email_subject=f"{event.title}: time or place changed",
    )


def _active_registration_count(event: Event) -> int:
    """Count active registrations for an event.

    Args:
        event: Target Event model instance.

    Returns:
        Integer count of registered attendees.
    """
    return Registration.objects.filter(
        event=event,
        status=Registration.Status.REGISTERED,
    ).count()


def _registration_count_subquery(status: str) -> Coalesce:
    """Build a correlated count of one registration status for each event row.

    Args:
        status: A ``Registration.Status`` value.

    Returns:
        Expression that yields the count, or 0 when there are none.
    """
    counted = (
        Registration.objects.filter(event=OuterRef("pk"), status=status)
        .order_by()
        .values("event")
        .annotate(total=Count("pk"))
        .values("total")
    )
    return Coalesce(Subquery(counted), 0)


def with_active_registration_count(queryset: QuerySet[Event]) -> QuerySet[Event]:
    """Annotate events with their registration counts.

    A correlated subquery keeps the counts exact when the caller joins memberships or
    associations, which would otherwise multiply registration rows.

    Args:
        queryset: Event queryset to annotate.

    Returns:
        Queryset whose events carry ``active_reg_count`` (registered), ``offered_reg_count``
        (spots offered and not yet claimed) and ``waitlist_count`` integers.
    """
    return queryset.annotate(
        active_reg_count=_registration_count_subquery(Registration.Status.REGISTERED),
        offered_reg_count=_registration_count_subquery(Registration.Status.OFFERED),
        waitlist_count=_registration_count_subquery(Registration.Status.WAITLISTED),
    )


def with_viewer_state(
    queryset: QuerySet[Event], user: User | AnonymousUser | object
) -> QuerySet[Event]:
    """Annotate events with the viewer's own registration status and officer role.

    Args:
        queryset: Event queryset to annotate.
        user: Viewing user.

    Returns:
        Queryset whose events carry ``viewer_registration_status``, ``viewer_is_officer`` and
        ``viewer_is_interested``.
    """
    if not getattr(user, "is_authenticated", False) or not isinstance(user, User):
        return queryset.annotate(
            viewer_registration_status=models.Value(None, output_field=models.CharField(null=True)),
            viewer_offer_expires_at=models.Value(
                None, output_field=models.DateTimeField(null=True)
            ),
            viewer_is_officer=models.Value(False, output_field=models.BooleanField()),
            viewer_is_interested=models.Value(False, output_field=models.BooleanField()),
        )
    own = Registration.objects.filter(event=OuterRef("pk"), user=user)
    own_status = own.values("status")[:1]
    own_offer_expires = own.values("offer_expires_at")[:1]
    manages = Event.objects.filter(pk=OuterRef("pk")).filter(_manages_event_q(user))
    interested = EventInterest.objects.filter(event=OuterRef("pk"), user=user)
    return queryset.annotate(
        viewer_registration_status=Subquery(own_status),
        viewer_offer_expires_at=Subquery(own_offer_expires),
        viewer_is_officer=Exists(manages),
        viewer_is_interested=Exists(interested),
    )


def approval_applies(audience: str, actor: User | AnonymousUser | object) -> bool:
    """Decide whether an event that ``actor`` publishes with this audience waits for staff review.

    Staff publishing always skips review. Otherwise ``ENGAGE_EVENT_APPROVAL`` decides: ``all``
    reviews every event, ``campus_audience`` reviews campus events, and ``none`` reviews nothing.

    Args:
        audience: The audience the event will have when it is published.
        actor: The user publishing the event.

    Returns:
        True when the publish must wait for a staff decision.
    """
    if _is_staff(actor):
        return False
    mode = settings.ENGAGE_EVENT_APPROVAL
    if mode == "all":
        return True
    return mode == "campus_audience" and audience == Event.Audience.CAMPUS


def _manages_event_q(user: User) -> Q:
    """Filter for the events a user runs: their own clubs' events and events they co-host.

    Args:
        user: A signed-in user.

    Returns:
        A Q over Event rows. Co-hosted events count only while the co-host club is active.
    """
    officer_orgs = officer_organization_ids(user)
    co_hosted = EventHost.objects.filter(
        organization__status=Organization.Status.ACTIVE,
        organization_id__in=officer_orgs,
    ).values("event_id")
    return Q(organization_id__in=officer_orgs) | Q(pk__in=co_hosted)


def can_manage_event(user: User | AnonymousUser | object, event: Event) -> bool:
    """Decide whether a user runs an event: edits it, checks people in and sees its roster.

    Staff, and officers of the hosting club, may. So may officers of a club co-hosting the event.
    Cancelling the event and changing its co-hosts stay with the hosting club, which the callers
    check with ``can_manage_organization`` directly.

    Args:
        user: The requesting user.
        event: The event.

    Returns:
        True when the user may manage the event.
    """
    if can_manage_organization(user, event.organization):
        return True
    if not isinstance(user, User):
        return False
    return EventHost.objects.filter(
        event=event,
        organization__status=Organization.Status.ACTIVE,
        organization_id__in=officer_organization_ids(user),
    ).exists()


def can_view_event(user: User | AnonymousUser | object, event: Event) -> bool:
    """Determine whether an event is visible to a user.

    Args:
        user: Requesting user.
        event: Target Event.

    Returns:
        True if the user has permission to view the event, False otherwise.
    """
    if event.organization.status != Organization.Status.ACTIVE:
        return False
    if can_manage_event(user, event):
        # Officers who run the event, of the hosting club or a co-host, see it at every status.
        return True
    if not organization_is_visible_to(user, event.organization):
        return False
    if event.status != Event.Status.PUBLISHED:
        if not getattr(user, "is_authenticated", False):
            return False
        if _is_staff(user) or can_manage_event(user, event):
            return True
        return (
            event.status == Event.Status.CANCELLED
            and isinstance(user, User)
            and Registration.objects.filter(
                event=event,
                user=user,
                status=Registration.Status.CANCELLED,
            ).exists()
        )
    if not getattr(user, "is_authenticated", False):
        return event.audience == Event.Audience.CAMPUS
    if _is_staff(user) or event.audience == Event.Audience.CAMPUS:
        return True
    if not isinstance(user, User):
        return False
    return Membership.objects.filter(
        organization=event.organization,
        user=user,
        state=Membership.State.ACTIVE,
    ).exists()


@transaction.atomic
def mark_event_interest(user: User, event: Event) -> EventInterest:
    """Mark an event as interested for a student. A repeat call changes nothing.

    This is a personal bookmark, not an RSVP: it holds no seat. It sends a notice only when the
    event is cancelled or its time or place changes. The User row is locked first, so an erasure
    cannot commit between the check and the insert.

    Args:
        user: The signed-in student.
        event: The event the student can see.

    Returns:
        The EventInterest row, new or existing.

    Raises:
        PermissionDenied: If the account is closed or the student cannot see the event.
    """
    lock_user_for_write(user, _INTEREST_CLOSED_REFUSAL)
    if not can_view_event(user, event):
        raise PermissionDenied("You cannot save this event.")
    interest, _ = EventInterest.objects.get_or_create(user=user, event=event)
    return interest


@transaction.atomic
def clear_event_interest(user: User, event: Event) -> None:
    """Remove a student's interested mark on an event. Removing a missing mark is a no-op.

    Visibility is not checked, so a student can clear a mark on an event that is no longer
    visible to them.

    Args:
        user: The signed-in student.
        event: The event to clear.
    """
    EventInterest.objects.filter(user=user, event=event).delete()


def _require_event_manager(actor: User, event: Event) -> None:
    """Ensure acting user has authority to manage an event.

    Args:
        actor: Acting user.
        event: Target Event.

    Raises:
        PermissionDenied: If the user does not run the event.
    """
    if not can_manage_event(actor, event):
        raise PermissionDenied("You cannot manage this event.")


def _check_capacity(event: Event) -> None:
    """Validate that event capacity is not lower than active registrations.

    Args:
        event: Target Event to check.

    Raises:
        ValidationError: If capacity is below currently registered count, on the capacity field.
    """
    if event.capacity is not None and _active_registration_count(event) > event.capacity:
        raise ValidationError({"capacity": "Capacity cannot be below active registrations."})


def _clean_online_url(value: str) -> str:
    """Strip an event's join link and check that it is an https link, or blank.

    Args:
        value: The link as sent, which may be blank when the event has no online part.

    Returns:
        The link without surrounding spaces, or an empty string when there is none.

    Raises:
        ValidationError: If the link is not an https URL.
    """
    cleaned = value.strip()
    if not cleaned:
        return ""
    try:
        URLValidator(schemes=["https"])(cleaned)
    except ValidationError as exc:
        raise ValidationError({"online_url": ONLINE_URL_MESSAGE}) from exc
    return cleaned


def _lock_event_cover(organization: Organization, asset_id: UUID | None) -> MediaAsset | None:
    """Lock an uploaded event cover of the hosting club, ready to attach.

    The asset must be an event cover uploaded for this club, so an image of one club cannot be
    used by another. Attaching it clears any orphan mark, so the purge keeps it. The club row is
    locked first, the order every path that changes an event's image uses.

    Args:
        organization: The hosting club.
        asset_id: The asset to attach, or None for no cover.

    Returns:
        The locked asset, or None when no cover is wanted.

    Raises:
        ValidationError: If the asset is not an event cover uploaded for this club.
    """
    if asset_id is None:
        return None
    _lock_organization(organization.pk)
    asset = (
        MediaAsset.objects.select_for_update()
        .filter(pk=asset_id, organization=organization, kind=MediaAsset.Kind.EVENT_COVER)
        .first()
    )
    if asset is None:
        raise ValidationError({"cover_id": "Choose an image uploaded for this club."})
    if asset.orphaned_at is not None:
        asset.orphaned_at = None
        asset.save(update_fields=["orphaned_at"])
    return asset


def _orphan_if_unused(asset_id: UUID | None) -> None:
    """Mark a replaced image as orphaned, unless a club, event, series or badge still uses it.

    The purge deletes an orphaned image after its retention period. Call this only after the row
    that replaced the image is saved, so the reference check does not see the old pointer.

    Args:
        asset_id: The replaced image, or None when nothing was replaced.
    """
    if asset_id is not None and not is_referenced(asset_id):
        MediaAsset.objects.filter(pk=asset_id).update(orphaned_at=timezone.now())


def _change_event_cover(actor: User, locked: Event, asset_id: UUID | None) -> UUID | None:
    """Attach or remove an event's cover, and report the image it replaced.

    The caller holds the event's row lock, saves the event, and then marks the returned image as
    orphaned with ``_orphan_if_unused``.

    Args:
        actor: Acting user, recorded in the audit event.
        locked: The locked event, whose organization is loaded.
        asset_id: The cover to attach, or None to remove the current one.

    Returns:
        The image this change replaced, or None when the cover did not change.

    Raises:
        PermissionDenied: If the cover changes and the actor cannot manage the club's images.
        ValidationError: If the asset is not an event cover uploaded for this club.
    """
    old_id = locked.cover_id
    # A save that sends the cover the event already has changes nothing, so a co-host may keep it.
    if asset_id == old_id:
        return None
    if not can_manage_organization(actor, locked.organization):
        raise PermissionDenied("Only the hosting club's officers can change this event's image.")
    new_asset = _lock_event_cover(locked.organization, asset_id)
    locked.cover = new_asset
    record(
        "event.image_changed",
        locked,
        actor=actor,
        organization=locked.organization,
        changes={
            "cover_id": [
                str(old_id) if old_id else None,
                str(asset_id) if asset_id else None,
            ]
        },
    )
    return old_id


@transaction.atomic
def create_event(
    actor: User,
    organization: Organization,
    *,
    title: str,
    starts_at: datetime,
    ends_at: datetime,
    description: str = "",
    category: str = Event.Category.WORKSHOP,
    status: str = Event.Status.DRAFT,
    audience: str | None = None,
    event_timezone: str = "UTC",
    location: str = "",
    capacity: int | None = None,
    timezone: str | None = None,
    waitlist_enabled: bool = False,
    waitlist_mode: str = Event.WaitlistMode.AUTO,
    offer_hours: int = 24,
    questions: Sequence[Mapping[str, Any]] = (),
    cover_id: UUID | None = None,
    online_url: str = "",
    accessibility_notes: str = "",
    free_food: bool = False,
) -> Event:
    """Create a new event in draft status for an organization.

    Args:
        actor: Acting user creating the event.
        organization: Hosting Organization.
        title: Title of the event.
        starts_at: Start timestamp with timezone.
        ends_at: End timestamp with timezone.
        description: Description of the event.
        category: Event category string.
        status: Initial status (must be draft).
        audience: Target audience (campus or members). None picks members for a course space
            (only enrolled, linked learners see it) and campus for every other organization.
        event_timezone: IANA timezone identifier.
        location: Venue or online meeting details.
        capacity: Maximum attendee capacity.
        timezone: Optional alias for event_timezone.
        waitlist_enabled: Whether a full event takes waitlist sign-ups.
        waitlist_mode: ``auto`` or ``offer`` for seats that open up.
        offer_hours: Hours a waitlisted person has to claim an offered spot.
        questions: RSVP questions to add, in order. They are saved with the event or not at all.
        cover_id: An event cover uploaded for this club, or None for no cover.
        online_url: Join link for an online part, https only, or blank.
        accessibility_notes: Plain-text notes on access, shown on the event page.
        free_food: Whether food is provided.

    Returns:
        Created Event model instance.

    Raises:
        ValidationError: If organization is archived, the initial status is not draft, the
            cover is not an event cover uploaded for this club, or the join link is not https.
        PermissionDenied: If actor cannot manage the organization.
    """
    if organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations cannot create events.")
    if not can_manage_organization(actor, organization):
        raise PermissionDenied("You cannot create events for this organization.")
    audience = _audience_for(organization, audience)
    if status != Event.Status.DRAFT:
        raise ValidationError("New events must start as drafts.")
    cover = _lock_event_cover(organization, cover_id)
    event = Event(
        organization=organization,
        cover=cover,
        creator=actor,
        title=title,
        description=description,
        category=category,
        status=status,
        audience=audience,
        starts_at=starts_at,
        ends_at=ends_at,
        timezone=event_timezone if timezone is None else timezone,
        location=location,
        online_url=_clean_online_url(online_url),
        accessibility_notes=accessibility_notes,
        free_food=free_food,
        capacity=capacity,
        waitlist_enabled=waitlist_enabled,
        waitlist_mode=waitlist_mode,
        offer_hours=offer_hours,
        checkin_pin=_seal_checkin_value(_new_checkin_pin()),
        checkin_secret=_seal_checkin_value(_new_checkin_secret()),
    )
    event.full_clean()
    event.save()
    for question in questions:
        _append_question(
            event,
            kind=question["kind"],
            label=question["label"],
            help_text=question.get("help_text", ""),
            options=question.get("options", []),
            required=question.get("required", False),
        )
    return event


def lock_shared_events(user: User, joined: User) -> list[Event]:
    """Lock the events that two accounts are both registered for, before any club row.

    Args:
        user: The account that stays when the two are joined.
        joined: The launch-only account that goes.

    Returns:
        The locked events, in primary key order.
    """
    return list(
        Event.objects.select_for_update()
        .filter(
            pk__in=Registration.objects.filter(user=user).values("event_id"),
        )
        .filter(pk__in=Registration.objects.filter(user=joined).values("event_id"))
        .order_by("pk")
    )


def _says_more(attendance: Attendance, current: Attendance | None) -> bool:
    """Check whether an attendance has to replace another one of the same person at an event.

    Args:
        attendance: The attendance of the account that goes.
        current: The attendance of the account that stays, if it has one.

    Returns:
        True when there is no other one. Otherwise a check-in that a person voided comes first,
        then one that counts because its registration was not cancelled, then a recorded time.
    """

    def weight(row: Attendance) -> tuple[bool, bool, bool]:
        is_registered = row.registration.status == Registration.Status.REGISTERED
        return row.is_voided, is_registered, not row.time_is_assumed

    return current is None or weight(attendance) > weight(current)


def join_registrations(user: User, joined: User, shared: Sequence[Event]) -> None:
    """Give every registration of a launch-only account to the account it is joined to.

    An import can register both accounts for one past event. The registration of the account that
    stays is kept. When it has no attendance, or the one of the other account says more, it takes
    that one, with the status it belongs to. A registration that staff or an officer cancelled
    stays cancelled and gets no attendance, because an import adds none to it either.

    Args:
        user: The account that stays.
        joined: The account that goes.
        shared: The locked events both accounts are registered for. All of them are imported.
    """
    registrations = {
        (registration.user_id, registration.event_id): registration
        for registration in Registration.objects.select_for_update(of=("self",))
        .select_related("attendance")
        .filter(event__in=shared, user__in=(user, joined))
        .order_by("pk")
    }
    for event in shared:
        own = registrations[user.pk, event.pk]
        other = registrations[joined.pk, event.pk]
        attendance = getattr(other, "attendance", None)
        current = getattr(own, "attendance", None)
        decided = [
            row
            for row in (own, other)
            if row.status == Registration.Status.CANCELLED
            and row.cancelled_by_id not in (None, user.pk, joined.pk)
        ]
        takes_other = (
            attendance is not None
            and _says_more(attendance, current)
            and not (own in decided and current is None)
        )
        status = decided[0] if decided else other if takes_other else own
        if status is other:
            for field in ("status", "cancelled_by_id", "cancelled_at"):
                setattr(own, field, getattr(other, field))
            own.save(update_fields=["status", "cancelled_by", "cancelled_at", "updated_at"])
        if attendance is not None and takes_other:
            if current is not None:
                current.delete()
            attendance.registration = own
            attendance.save(update_fields=["registration", "updated_at"])
        elif attendance is not None:
            attendance.delete()
        # An attendance protects its registration, so this comes after it.
        other.delete()
    Registration.objects.filter(user=joined).update(user=user)


def _move_assumed_check_ins(event: Event, old_start: datetime) -> None:
    """Move the check-ins that an import put at the start of an event, when the start moves.

    Args:
        event: The locked event, with its new times saved.
        old_start: When the event started before.
    """
    if event.source == RecordSource.IMPORTED and event.starts_at != old_start:
        Attendance.objects.filter(registration__event=event, time_is_assumed=True).update(
            checked_in_at=event.starts_at, updated_at=timezone.now()
        )


@transaction.atomic
def import_past_event(
    actor: User, organization: Organization, event: Event | None, fields: Mapping[str, Any]
) -> Event:
    """Record an event that another system ran, or write new values to one recorded before.

    The event is published at once, because it is history. No one is told, and it gets no check-in
    PIN. A club that is inactive or archived today can still have past events.

    Args:
        actor: Campus staff member who runs the import.
        organization: The club that ran the event.
        event: The imported event to change, or None to record a new one.
        fields: The values to write. A new event needs ``title``, ``starts_at`` and ``ends_at``.

    Returns:
        The saved event.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If a value is refused or the event has not ended yet.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can import events.")
    if event is None:
        locked = Event(
            organization=organization,
            creator=actor,
            source=RecordSource.IMPORTED,
            status=Event.Status.PUBLISHED,
            audience=_audience_for(organization, None),
            timezone=settings.TIME_ZONE,
        )
    else:
        locked = Event.objects.select_for_update().get(pk=event.pk)
        locked.calendar_sequence += 1
    old_start = locked.starts_at
    for field, value in fields.items():
        setattr(locked, field, value)
    locked.full_clean()
    if locked.ends_at > timezone.now():
        raise ValidationError({"ends_at": UPCOMING_EVENT_REFUSAL})
    locked.save()
    if event is not None:
        _move_assumed_check_ins(locked, old_start)
    return locked


@transaction.atomic
def import_attendance(
    actor: User, event: Event, arrivals: Mapping[UUID, datetime | None]
) -> dict[UUID, tuple[Attendance | None, bool]]:
    """Record that people were at an imported event. No one is told, and no grade is sent.

    A check-in that is there already stays as it is, also when it was voided.

    Args:
        actor: Campus staff member who runs the import.
        event: The imported event.
        arrivals: When each person arrived, by the primary key of their account. None means the
            start of the event.

    Returns:
        For each person the attendance, and whether it was created. The attendance is None when
        the person's registration was cancelled in Engage.

    Raises:
        PermissionDenied: If the actor is not campus staff, or an account is closed.
        ValidationError: If the event was not imported, or is not published any more.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can import attendance.")
    users = User.objects.select_for_update(no_key=True).filter(pk__in=arrivals).order_by("pk")
    if sum(user.is_active and user.deleted_at is None for user in users) != len(arrivals):
        raise PermissionDenied("This account is closed.")
    event = Event.objects.select_for_update().get(pk=event.pk)
    if event.source != RecordSource.IMPORTED:
        raise ValidationError("Only an imported event can get imported attendance.")
    if event.status != Event.Status.PUBLISHED:
        raise ValidationError("This event was cancelled in Engage.")
    registrations = {
        registration.user_id: registration
        for registration in Registration.objects.select_for_update()
        .filter(event=event, user__in=arrivals)
        .order_by("pk")
    }
    for registration in Registration.objects.bulk_create(
        Registration(event=event, user_id=user_id)
        for user_id in arrivals
        if user_id not in registrations
    ):
        registrations[registration.user_id] = registration
    existing = {
        attendance.registration_id: attendance
        for attendance in Attendance.objects.filter(registration__in=registrations.values())
    }
    created = {
        attendance.registration_id: attendance
        for attendance in Attendance.objects.bulk_create(
            Attendance(
                registration=registration,
                source=RecordSource.IMPORTED,
                checked_in_at=arrivals[user_id] or event.starts_at,
                time_is_assumed=arrivals[user_id] is None,
            )
            for user_id, registration in registrations.items()
            if registration.pk not in existing
            and registration.status == Registration.Status.REGISTERED
        )
    }
    return {
        user_id: (
            existing.get(registration.pk) or created.get(registration.pk),
            registration.pk in created,
        )
        for user_id, registration in registrations.items()
    }


def _transition_status(locked: Event, actor: User, requested: str, *, audience: str) -> None:
    """Move an event through its lifecycle: draft, waiting for review, published, cancelled.

    A publish from draft goes live, or waits for review when ``approval_applies``. Only staff can
    publish an event that waits, and staff publishing skips review, so an officer's publish request
    leaves a waiting event where it is until a reviewer decides. A waiting event can be withdrawn
    back to draft. Published events can be cancelled.

    Args:
        locked: Locked Event instance.
        actor: Acting user.
        requested: Requested target status.
        audience: The audience the event has once this save applies.

    Raises:
        ValidationError: If transition violates lifecycle sequence.
    """
    if requested == locked.status:
        return
    if locked.status == Event.Status.DRAFT and requested == Event.Status.PUBLISHED:
        if approval_applies(audience, actor):
            locked.status = Event.Status.PENDING_REVIEW
        else:
            locked.status = Event.Status.PUBLISHED
        return
    if locked.status == Event.Status.PENDING_REVIEW and requested == Event.Status.PUBLISHED:
        if _is_staff(actor):
            locked.status = Event.Status.PUBLISHED
        return
    if locked.status == Event.Status.PENDING_REVIEW and requested == Event.Status.DRAFT:
        locked.status = Event.Status.DRAFT
        return
    if locked.status == Event.Status.PUBLISHED and requested == Event.Status.CANCELLED:
        locked.status = requested
        locked.cancelled_by = actor
        locked.cancelled_at = timezone.now()
        locked.calendar_sequence += 1
        return
    raise ValidationError("Events must move draft → published → cancelled.")


@transaction.atomic
def update_event(actor: User, event: Event, **changes: Any) -> Event:
    """Update event fields with validation and calendar sequence bumping.

    Args:
        actor: Acting user.
        event: Target Event to modify.
        **changes: Keyword arguments of fields to update. ``cover_id`` attaches an uploaded event
            cover of the hosting club, or removes it when None; only the hosting club may change it.

    Returns:
        Updated Event model instance.

    Raises:
        PermissionDenied: If actor lacks management rights, or may not change the cover.
        ValidationError: If event is cancelled, organization is archived, capacity negative, an
            imported event would end in the future, or the cover is not an event cover uploaded for
            the hosting club.
    """
    locked = Event.objects.select_for_update().select_related("organization").get(pk=event.pk)
    if not can_manage_event(actor, locked):
        raise PermissionDenied("You cannot edit this event.")
    if locked.status == Event.Status.CANCELLED:
        raise ValidationError("Cancelled events are immutable.")
    replaced_cover_id: UUID | None = None
    if "cover_id" in changes:
        replaced_cover_id = _change_event_cover(actor, locked, changes.pop("cover_id"))

    old_status = locked.status
    old_schedule = {field: getattr(locked, field) for field in SCHEDULE_FIELDS}
    old_audience = locked.audience
    old_online_url = locked.online_url
    requested_status = changes.pop("status", locked.status)
    if requested_status == Event.Status.CANCELLED and not can_manage_organization(
        actor, locked.organization
    ):
        raise PermissionDenied("Only the hosting club can cancel this event.")
    if (
        locked.organization.status != Organization.Status.ACTIVE
        and requested_status != Event.Status.CANCELLED
    ):
        raise ValidationError("Archived organizations cannot change events.")
    new_audience = str(changes.get("audience", locked.audience))
    if (
        old_status == Event.Status.PUBLISHED
        and locked.audience == Event.Audience.MEMBER
        and new_audience == Event.Audience.CAMPUS
        and approval_applies(Event.Audience.CAMPUS, actor)
    ):
        # An event published to members only was never reviewed as a campus event.
        raise ValidationError(
            {"audience": "Ask staff to review this event before it is opened to campus."}
        )
    _transition_status(locked, actor, str(requested_status), audience=new_audience)
    if locked.status == Event.Status.CANCELLED:
        _cancel_active_registrations(actor, locked)
    calendar_changed = locked.status != old_status
    schedule_or_place_changed = False
    for field, value in changes.items():
        if field in CALENDAR_FIELDS - {"status"}:
            old_value = getattr(locked, field)
            if field == "capacity":
                if value is not None:
                    int_val = int(value)
                    if int_val < 0:
                        raise ValidationError("Capacity cannot be negative.")
                    locked.capacity = int_val
                else:
                    locked.capacity = None
            else:
                setattr(locked, field, value)
            calendar_changed = calendar_changed or old_value != value
            if field in SCHEDULE_OR_PLACE_FIELDS and old_value != value:
                schedule_or_place_changed = True
        elif field in WAITLIST_FIELDS:
            setattr(locked, field, value)
        elif field in DETAIL_FIELDS:
            if field == "online_url":
                value = _clean_online_url(value)
            setattr(locked, field, value)
    # A new join link is news for registrants, like a new time or place. It does not bump the
    # calendar sequence, because the calendar never carries the link.
    join_link_changed = locked.online_url != old_online_url
    locked.full_clean()
    if locked.source == RecordSource.IMPORTED and locked.ends_at > timezone.now():
        raise ValidationError({"ends_at": IMPORTED_EVENT_REFUSAL})
    if locked.capacity is not None:
        _check_capacity(locked)
    if calendar_changed and requested_status != Event.Status.CANCELLED:
        locked.calendar_sequence += 1
    locked.save()
    _orphan_if_unused(replaced_cover_id)
    if locked.starts_at != old_schedule["starts_at"]:
        # A reminder sent for the old time must not stop the one for the new time.
        ReminderDispatch.objects.filter(registration__event=locked).delete()
        _move_assumed_check_ins(locked, old_schedule["starts_at"])
    if locked.status == Event.Status.PUBLISHED:
        # A larger capacity, or a waitlist turned on, can open seats. Promotion is a no-op when no
        # seat is free, so a capacity decrease never moves anyone off the waitlist.
        _promote_waitlist(locked)
    if old_status in (Event.Status.DRAFT, Event.Status.PENDING_REVIEW) and (
        locked.status == Event.Status.PUBLISHED
    ):
        _enqueue_new_event_fanout(
            actor, locked, once_per_series=old_status == Event.Status.PENDING_REVIEW
        )
    elif (
        (schedule_or_place_changed or join_link_changed)
        and old_status == Event.Status.PUBLISHED
        and locked.status == Event.Status.PUBLISHED
        # Nobody needs a change notice about an event that has already ended.
        and locked.ends_at >= timezone.now()
    ):
        if schedule_or_place_changed:
            _notify_event_updated(locked, "time_or_place")
        elif locked.online_url:
            # Removing the link notifies nobody: there is nothing new to go to.
            _notify_event_updated(locked, "join_link")
    if locked.status != old_status:
        record(
            "event.status_changed",
            locked,
            actor=actor,
            organization=locked.organization,
            changes={
                "title": locked.title,
                "status": [old_status, locked.status],
            },
        )
    schedule_changes = {
        field: [old, getattr(locked, field)]
        for field, old in old_schedule.items()
        if getattr(locked, field) != old
    }
    if schedule_changes:
        record(
            "event.schedule_changed",
            locked,
            actor=actor,
            organization=locked.organization,
            changes={"title": locked.title, **schedule_changes},
        )
    if locked.audience != old_audience:
        record(
            "event.audience_changed",
            locked,
            actor=actor,
            organization=locked.organization,
            changes={"title": locked.title, "audience": [old_audience, locked.audience]},
        )
    if join_link_changed:
        record(
            "event.online_link_changed",
            locked,
            actor=actor,
            organization=locked.organization,
            changes={
                "title": locked.title,
                "online_url": [old_online_url, locked.online_url],
            },
        )
    _announce_event_change(locked, old_status, calendar_changed=calendar_changed)
    return locked


@transaction.atomic
def publish_event(actor: User, event: Event) -> Event:
    """Publish a draft event making it visible to its audience.

    Args:
        actor: Acting manager user.
        event: Draft Event to publish.

    Returns:
        Published Event instance.
    """
    return update_event(actor, event, status=Event.Status.PUBLISHED)


@transaction.atomic
def withdraw_event(actor: User, event: Event) -> Event:
    """Take an event waiting for review back to draft, so its officers can change it and resend it.

    Args:
        actor: Acting manager of the event.
        event: The event, waiting for review.

    Returns:
        The Event, now a draft.

    Raises:
        ValidationError: If the event is not waiting for review.
    """
    locked = Event.objects.select_for_update().get(pk=event.pk)
    if locked.status != Event.Status.PENDING_REVIEW:
        raise ValidationError("Only an event waiting for review can be withdrawn.")
    return update_event(actor, locked, status=Event.Status.DRAFT)


@transaction.atomic
def cancel_event(actor: User, event: Event) -> Event:
    """Cancel a published event.

    Args:
        actor: Acting manager user.
        event: Target Event to cancel.

    Returns:
        Cancelled Event instance.
    """
    locked = Event.objects.select_for_update().get(pk=event.pk)
    if locked.status == Event.Status.CANCELLED:
        return locked
    return update_event(actor, locked, status=Event.Status.CANCELLED)


REVIEW_COMMENT_MAX = 2000


def _managing_officers(event: Event) -> QuerySet[User]:
    """List the people who run an event and should hear about a review decision.

    Args:
        event: The event under review.

    Returns:
        Active, not erased officers of the hosting club and of its active co-hosts.
    """
    clubs = Q(organization=event.organization) | Q(
        organization__in=EventHost.objects.filter(
            event=event, organization__status=Organization.Status.ACTIVE
        ).values("organization_id")
    )
    return User.objects.filter(
        pk__in=Membership.objects.filter(
            clubs,
            role=Membership.Role.OFFICER,
            state=Membership.State.ACTIVE,
        ).values("user_id"),
        is_active=True,
        deleted_at__isnull=True,
    )


@transaction.atomic
def review_event(
    actor: User,
    event: Event,
    *,
    decision: str,
    expected_updated_at: datetime,
    comment: str = "",
) -> EventReview:
    """Record a staff decision on an event that is waiting for review.

    Approval publishes the event through ``update_event``, so the new-event notice is queued in
    the same transaction as the decision. Requesting changes sends the event back to draft with
    the reviewer's comment. Either way the officers who run the event are told, and the decision
    is audited. The decision applies only to the version the reviewer saw: if the officers changed
    the event since the queue was loaded, nothing is decided and the reviewer reloads the queue.

    Args:
        actor: The reviewer. Must be campus staff.
        event: The event, waiting for review.
        decision: ``approved`` or ``changes_requested``.
        expected_updated_at: The event's ``updated_at`` as the reviewer's queue showed it.
        comment: Reviewer's note. Required when changes are requested.

    Returns:
        The EventReview row written for the decision.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If the decision or comment is invalid, the event is not waiting, or it
            changed since the reviewer saw it.
    """
    if not _is_staff(actor):
        raise PermissionDenied("Only campus staff can review events.")
    if decision not in EventReview.Decision.values:
        raise ValidationError({"decision": "Choose approve or request changes."})
    text = comment.strip()
    if len(text) > REVIEW_COMMENT_MAX:
        raise ValidationError(
            {"comment": f"Keep the comment under {REVIEW_COMMENT_MAX} characters."}
        )
    if decision == EventReview.Decision.CHANGES_REQUESTED and not text:
        raise ValidationError({"comment": "Say what needs to change before the event can go live."})
    locked = Event.objects.select_for_update().select_related("organization").get(pk=event.pk)
    if locked.status != Event.Status.PENDING_REVIEW:
        raise ValidationError("This event is not waiting for review.")
    if locked.updated_at != expected_updated_at:
        raise ValidationError("This event changed since you opened it. Reload the queue.")
    review = EventReview.objects.create(
        event=locked, reviewer=actor, decision=decision, comment=text
    )
    audit = {"title": locked.title, "decision": decision, "comment": text}
    if decision == EventReview.Decision.APPROVED:
        update_event(actor, locked, status=Event.Status.PUBLISHED)
        record(
            "event.review_approved",
            locked,
            actor=actor,
            organization=locked.organization,
            changes=audit,
        )
        title = f"Approved: {locked.title}"
        body = f"{locked.title} is published. Members can now see it."
    else:
        locked.status = Event.Status.DRAFT
        locked.save(update_fields=["status", "updated_at"])
        record(
            "event.review_changes_requested",
            locked,
            actor=actor,
            organization=locked.organization,
            changes=audit,
        )
        title = f"Changes requested: {locked.title}"
        body = f"Before {locked.title} can go live: {text}"
    notify_many(
        _managing_officers(locked),
        NotificationKind.EVENT_REVIEW,
        title=title,
        body=body,
        url=f"/events/{locked.pk}",
        organization=locked.organization,
        event=locked,
        email_subject=title,
        email_body=body,
    )
    return review


def _require_hosting_club(actor: User, event: Event) -> None:
    """Check that a co-host change may be made: the hosting club runs it, and the event is live.

    Args:
        actor: The user asking for the change.
        event: The locked event.

    Raises:
        PermissionDenied: If the actor does not run the hosting club.
        ValidationError: If the event is cancelled or the hosting club is archived.
    """
    if not can_manage_organization(actor, event.organization):
        raise PermissionDenied("Only the hosting club can change co-hosts.")
    if event.status == Event.Status.CANCELLED:
        raise ValidationError("Cancelled events cannot change co-hosts.")
    if event.organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations cannot change events.")


@transaction.atomic
def add_co_host(actor: User, event: Event, organization: Organization) -> EventHost:
    """Add an active club as co-host of an event, so its officers can run the event too.

    The co-host's officers can edit the event, check people in and see the roster. They cannot
    cancel the event or change its co-hosts, which stay with the hosting club.

    Args:
        actor: The hosting club's officer, or campus staff.
        event: The event to co-host.
        organization: The club to add.

    Returns:
        The new EventHost row.

    Raises:
        PermissionDenied: If the actor does not run the hosting club.
        ValidationError: If the club is the host, not a visible active club, or already a
            co-host. Course spaces are never co-hosts.
    """
    locked = Event.objects.select_for_update().select_related("organization").get(pk=event.pk)
    _require_hosting_club(actor, locked)
    if organization.pk == locked.organization_id:
        raise ValidationError({"organization": "The hosting club is already on this event."})
    if (
        organization.kind != Organization.Kind.CLUB
        or organization.status != Organization.Status.ACTIVE
        or not organization_is_visible_to(actor, organization)
    ):
        # One message for all three: the actor may not see the club, or it is not a live club.
        raise ValidationError({"organization": "Choose an active club you can see."})
    if EventHost.objects.filter(event=locked, organization=organization).exists():
        raise ValidationError({"organization": "This club already co-hosts the event."})
    host = EventHost.objects.create(event=locked, organization=organization)
    locked.save(update_fields=["updated_at"])
    record(
        "event.co_host_added",
        locked,
        actor=actor,
        organization=locked.organization,
        changes={"title": locked.title, "co_host": organization.name},
    )
    return host


@transaction.atomic
def remove_co_host(actor: User, event: Event, organization: Organization) -> None:
    """Take a co-host off an event. The co-host's officers lose their access to it.

    Args:
        actor: The hosting club's officer, or campus staff.
        event: The event.
        organization: The co-host club to remove.

    Raises:
        PermissionDenied: If the actor does not run the hosting club.
        ValidationError: If the club does not co-host the event.
    """
    locked = Event.objects.select_for_update().select_related("organization").get(pk=event.pk)
    _require_hosting_club(actor, locked)
    host = EventHost.objects.filter(event=locked, organization=organization).first()
    if host is None:
        raise ValidationError({"organization": "This club is not a co-host of the event."})
    host.delete()
    locked.save(update_fields=["updated_at"])
    record(
        "event.co_host_removed",
        locked,
        actor=actor,
        organization=locked.organization,
        changes={"title": locked.title, "co_host": organization.name},
    )


@transaction.atomic
def set_event_capacity(actor: User, event: Event, capacity: int | None) -> Event:
    """Adjust attendee registration capacity for an event.

    Args:
        actor: Acting manager user.
        event: Target Event.
        capacity: New capacity integer or None for unlimited.

    Returns:
        Updated Event instance.

    Raises:
        ValidationError: If capacity is negative or below current active count.
    """
    if capacity is not None and capacity < 0:
        raise ValidationError("Capacity cannot be negative.")
    return update_event(actor, event, capacity=capacity)


@transaction.atomic
def rotate_checkin_pin(actor: User, event: Event) -> Event:
    """Replace the self-check-in PIN and room-code secret of an event with fresh random ones.

    Both are replaced at once, so every room code already on screen and the PIN shown before stop
    working. Between rotations the PIN does not change, so the Present screen keeps it hidden until
    an officer asks to see it.

    Args:
        actor: Acting manager user.
        event: Target Event.

    Returns:
        Event instance carrying the new PIN.

    Raises:
        PermissionDenied: If actor cannot manage the event organization.
        ValidationError: If the event is cancelled or ENGAGE_SECRETS_KEY is not usable.
    """
    locked = Event.objects.select_for_update().select_related("organization").get(pk=event.pk)
    _require_event_manager(actor, locked)
    if locked.status == Event.Status.CANCELLED:
        raise ValidationError("Cancelled events are immutable.")
    locked.checkin_pin = seal_checkin_value(_new_checkin_pin())
    locked.checkin_secret = new_checkin_secret_token()
    locked.save(update_fields=["checkin_pin", "checkin_secret", "updated_at"])
    record(
        "event.pin_rotated",
        locked,
        actor=actor,
        organization=locked.organization,
        changes={"title": locked.title, "rotated": True},
    )
    return locked


def _cancel_active_registrations(actor: User, event: Event) -> None:
    """Cancel every live registration of an event being cancelled and notify attendees.

    Live means registered, waitlisted or offered a spot. Each attendee gets the same notice. Nobody
    gets one for an imported event: it is history, and cancelling it only corrects the record.

    Args:
        actor: Acting manager user.
        event: Locked Event being cancelled.
    """
    now = event.cancelled_at or timezone.now()
    # of=("self",): the joined User row is only read for the recipient address. A plain lock would
    # take it FOR UPDATE after the event, which inverts the User-first order erasure uses.
    registrations = (
        Registration.objects.select_for_update(of=("self",))
        .select_related("user")
        .filter(event=event, status__in=_LIVE_STATUSES)
    )
    users: list[User] = []
    cancelled_pks: list[UUID] = []
    for registration in registrations:
        registration.status = Registration.Status.CANCELLED
        registration.cancelled_by = actor
        registration.cancelled_at = now
        registration.waitlisted_at = None
        registration.offer_expires_at = None
        registration.save()
        users.append(registration.user)
        cancelled_pks.append(registration.pk)
    ReminderDispatch.objects.filter(registration_id__in=cancelled_pks).delete()
    if event.source == RecordSource.IMPORTED:
        return
    notify_many(
        users,
        NotificationKind.EVENT_CANCELLED,
        title=f"{event.title} has been cancelled",
        body=f"{event.title} has been cancelled. Your registration was removed.",
        url=f"/events/{event.pk}",
        organization=event.organization,
        event=event,
        email_subject=f"{event.title}: event cancelled",
        email_body=f"{event.title} ({event.starts_at.isoformat()}) — event cancelled.",
    )
    _notify_interested(event, cancelled=True, already_told={user.pk for user in users})


# Event questions and waivers (D4). Officers add questions up to a cap. Once any attendee has
# answered for an event, its existing questions cannot change or be removed, so an answer keeps the
# meaning it was given under.
EVENT_QUESTION_LIMIT = 20
QUESTION_LABEL_MAX = 300
QUESTION_HELP_MAX = 2000
QUESTION_OPTION_MAX = 200
QUESTION_OPTIONS_LIMIT = 20
ANSWER_SHORT_MAX = 500
ANSWER_LONG_MAX = 4000
# Fields that cannot change once an attendee has answered for the event. Sort and required may.
QUESTION_FIXED_AFTER_ANSWERS = frozenset({"kind", "label", "help_text", "options"})
ANSWERS_LOCKED_MESSAGE = (
    "Attendees have already answered this event's questions. You can add new questions, "
    "but not change or remove existing ones."
)


def _clean_question(
    *,
    kind: str,
    label: str,
    help_text: str,
    options: Sequence[str],
    required: bool,
) -> dict[str, Any]:
    """Check one question's fields and return them in the form the model stores.

    Args:
        kind: One of EventQuestion.Kind.
        label: The question, or the agreement's checkbox text.
        help_text: Optional explanation, or the full waiver text for an agreement.
        options: Choices for single and multi choice questions; empty for every other kind.
        required: Whether an RSVP must answer the question.

    Returns:
        Keyword values for an EventQuestion row, with whitespace trimmed.

    Raises:
        ValidationError: Keyed by field name, when any field is out of range.
    """
    errors: dict[str, str] = {}
    if kind not in EventQuestion.Kind.values:
        errors["kind"] = "Choose a question type."
    clean_label = str(label or "").strip()
    if not clean_label:
        errors["label"] = "Write the question attendees will answer."
    elif len(clean_label) > QUESTION_LABEL_MAX:
        errors["label"] = f"Keep the question under {QUESTION_LABEL_MAX} characters."
    clean_help = str(help_text or "").strip()
    if len(clean_help) > QUESTION_HELP_MAX:
        errors["help_text"] = f"Keep the text under {QUESTION_HELP_MAX} characters."
    clean_options = [str(option).strip() for option in options]
    if kind in EventQuestion.CHOICE_KINDS:
        if len(clean_options) < 2:
            errors["options"] = "Add at least two options."
        elif len(clean_options) > QUESTION_OPTIONS_LIMIT:
            errors["options"] = f"Use at most {QUESTION_OPTIONS_LIMIT} options."
        elif any(not option for option in clean_options):
            errors["options"] = "Options cannot be blank."
        elif any(len(option) > QUESTION_OPTION_MAX for option in clean_options):
            errors["options"] = f"Keep each option under {QUESTION_OPTION_MAX} characters."
        elif len(set(clean_options)) != len(clean_options):
            errors["options"] = "Each option must be different."
    elif clean_options:
        errors["options"] = "Only choice questions take options."
    if errors:
        raise ValidationError(errors)
    return {
        "kind": kind,
        "label": clean_label,
        "help_text": clean_help,
        "options": clean_options if kind in EventQuestion.CHOICE_KINDS else [],
        "required": bool(required),
    }


def _append_question(
    event: Event,
    *,
    kind: str,
    label: str,
    help_text: str = "",
    options: Sequence[str] = (),
    required: bool = False,
) -> EventQuestion:
    """Add a question at the end of an event's list. The caller holds the Event row lock.

    Args:
        event: The event the question belongs to.
        kind: One of EventQuestion.Kind.
        label: The question, or the agreement's checkbox text.
        help_text: Optional explanation, or the full waiver text.
        options: Choices for choice kinds.
        required: Whether an RSVP must answer the question.

    Returns:
        The saved EventQuestion.

    Raises:
        ValidationError: If the event is at its question limit, or a field is invalid.
    """
    if event.questions.count() >= EVENT_QUESTION_LIMIT:
        raise ValidationError(f"An event can have at most {EVENT_QUESTION_LIMIT} questions.")
    cleaned = _clean_question(
        kind=kind,
        label=label,
        help_text=help_text,
        options=list(options),
        required=required,
    )
    top = event.questions.aggregate(top=Max("sort"))["top"] or 0
    return EventQuestion.objects.create(event=event, sort=top + 1, **cleaned)


def _lock_event_for_questions(actor: User, event_pk: UUID) -> Event:
    """Lock an event for a question change and check that the actor may change it.

    Args:
        actor: The user changing the questions.
        event_pk: Primary key of the event.

    Returns:
        The locked Event, with its organization loaded.

    Raises:
        PermissionDenied: If the actor cannot manage the event's organization.
        ValidationError: If the event is cancelled or its organization is archived.
    """
    locked = Event.objects.select_for_update().select_related("organization").get(pk=event_pk)
    _require_event_manager(actor, locked)
    if locked.status == Event.Status.CANCELLED:
        raise ValidationError("Cancelled events are immutable.")
    if locked.organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations cannot change events.")
    return locked


def event_needs_answers(event: Event) -> bool:
    """Say whether joining the event needs answers, because it has a required question.

    Args:
        event: The event.

    Returns:
        True when a seat cannot be taken without the attendee's answers.
    """
    return event.questions.filter(required=True).exists()


def _answers_exist(event: Event) -> bool:
    """Return whether any attendee has answered a question for the event.

    Args:
        event: The event to check.

    Returns:
        True once at least one answer row exists for the event.
    """
    return RegistrationAnswer.objects.filter(registration__event=event).exists()


@transaction.atomic
def add_event_question(
    actor: User,
    event: Event,
    *,
    kind: str,
    label: str,
    help_text: str = "",
    options: Sequence[str] = (),
    required: bool = False,
) -> EventQuestion:
    """Add a question to an event's RSVP form. Allowed at any time, even after answers exist.

    Args:
        actor: The event manager adding the question.
        event: The event the question belongs to.
        kind: One of EventQuestion.Kind.
        label: The question, or the agreement's checkbox text.
        help_text: Optional explanation, or the full waiver text.
        options: Choices for choice kinds.
        required: Whether an RSVP must answer the question.

    Returns:
        The saved EventQuestion.

    Raises:
        PermissionDenied: If the actor cannot manage the event.
        ValidationError: If the event is cancelled, at its limit, or a field is invalid.
    """
    locked = _lock_event_for_questions(actor, event.pk)
    question = _append_question(
        locked,
        kind=kind,
        label=label,
        help_text=help_text,
        options=options,
        required=required,
    )
    locked.save(update_fields=["updated_at"])
    record(
        "event.question_added",
        question,
        actor=actor,
        organization=locked.organization,
        changes={"event_title": locked.title, "kind": question.kind, "label": question.label},
    )
    return question


@transaction.atomic
def update_event_question(actor: User, question: EventQuestion, **changes: Any) -> EventQuestion:
    """Change a question. Once anyone has answered, only sort and required may change.

    Args:
        actor: The event manager changing the question.
        question: The question to change.
        **changes: Any of kind, label, help_text, options, required and sort.

    Returns:
        The saved EventQuestion.

    Raises:
        PermissionDenied: If the actor cannot manage the event.
        ValidationError: If a field is invalid, the question is gone, or a fixed field would
            change after answers exist.
    """
    locked_event = _lock_event_for_questions(actor, question.event_id)
    locked = EventQuestion.objects.filter(pk=question.pk, event=locked_event).first()
    if locked is None:
        raise ValidationError("This question no longer exists. Reload the event and try again.")
    kind = str(changes.get("kind", locked.kind))
    options = changes.get("options", locked.options if kind in EventQuestion.CHOICE_KINDS else [])
    cleaned = _clean_question(
        kind=kind,
        label=str(changes.get("label", locked.label)),
        help_text=str(changes.get("help_text", locked.help_text)),
        options=list(options),
        required=bool(changes.get("required", locked.required)),
    )
    changed = sorted(name for name, value in cleaned.items() if getattr(locked, name) != value)
    if _answers_exist(locked_event) and QUESTION_FIXED_AFTER_ANSWERS.intersection(changed):
        raise ValidationError(ANSWERS_LOCKED_MESSAGE)
    for name, value in cleaned.items():
        setattr(locked, name, value)
    if "sort" in changes and int(changes["sort"]) != locked.sort:
        locked.sort = int(changes["sort"])
        changed.append("sort")
    locked.save()
    if changed:
        locked_event.save(update_fields=["updated_at"])
        record(
            "event.question_updated",
            locked,
            actor=actor,
            organization=locked_event.organization,
            changes={"event_title": locked_event.title, "fields": changed},
        )
    return locked


@transaction.atomic
def delete_event_question(actor: User, question: EventQuestion) -> None:
    """Remove a question. Refused once anyone has answered for the event.

    Args:
        actor: The event manager removing the question.
        question: The question to remove.

    Raises:
        PermissionDenied: If the actor cannot manage the event.
        ValidationError: If anyone has answered for the event, or the question is gone.
    """
    locked_event = _lock_event_for_questions(actor, question.event_id)
    locked = EventQuestion.objects.filter(pk=question.pk, event=locked_event).first()
    if locked is None:
        raise ValidationError("This question no longer exists. Reload the event and try again.")
    if _answers_exist(locked_event):
        raise ValidationError(ANSWERS_LOCKED_MESSAGE)
    record(
        "event.question_removed",
        locked,
        actor=actor,
        organization=locked_event.organization,
        changes={"event_title": locked_event.title, "label": locked.label},
    )
    locked_event.save(update_fields=["updated_at"])
    locked.delete()


def _is_blank(value: Any) -> bool:
    """Return whether an answer carries nothing: no value, empty text or an empty list.

    Args:
        value: The answer as sent.

    Returns:
        True when the answer is empty.
    """
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return isinstance(value, list) and not value


def _checked_answer(question: EventQuestion, value: Any) -> tuple[str | None, Any]:
    """Check one answer against its question.

    Args:
        question: The question being answered.
        value: The answer as sent.

    Returns:
        The error message (None when valid), and the value to store (None when nothing is stored).
    """
    kind = question.kind
    if kind == EventQuestion.Kind.CHECKBOX_ACK:
        if value is True:
            return None, True
        if value is None or value is False:
            return ("Tick the box to agree." if question.required else None), None
        return "Tick the box, or leave it empty.", None
    if _is_blank(value):
        return ("This question is required." if question.required else None), None
    if kind in (EventQuestion.Kind.SHORT_TEXT, EventQuestion.Kind.LONG_TEXT):
        if not isinstance(value, str):
            return "Answer with text.", None
        limit = ANSWER_SHORT_MAX if kind == EventQuestion.Kind.SHORT_TEXT else ANSWER_LONG_MAX
        text = value.strip()
        if len(text) > limit:
            return f"Keep your answer under {limit} characters.", None
        return None, text
    allowed = set(question.options)
    if kind == EventQuestion.Kind.SINGLE_CHOICE:
        if not isinstance(value, str) or value.strip() not in allowed:
            return "Choose one of the options.", None
        return None, value.strip()
    if not isinstance(value, list) or any(
        not isinstance(item, str) or item.strip() not in allowed for item in value
    ):
        return "Choose from the options.", None
    chosen = [item.strip() for item in value]
    if len(set(chosen)) != len(chosen):
        return "Choose each option once.", None
    return None, chosen


def _checked_answers(
    questions: Sequence[EventQuestion],
    raw: Any,
) -> list[tuple[EventQuestion, Any]]:
    """Check an RSVP's answers against every question the event asks.

    Args:
        questions: The event's questions, in display order.
        raw: The answers as sent: a mapping of question id to value, or None for none.

    Returns:
        The (question, value) pairs to store. Blank optional answers are left out.

    Raises:
        ValidationError: Keyed by question id, with one message per problem.
    """
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ValidationError({"answers": "Send answers as an object keyed by question id."})
    known = {str(question.pk) for question in questions}
    errors: dict[str, str] = {
        str(key): "This question does not belong to this event."
        for key in raw
        if str(key) not in known
    }
    pairs: list[tuple[EventQuestion, Any]] = []
    for question in questions:
        message, value = _checked_answer(question, raw.get(str(question.pk)))
        if message:
            errors[str(question.pk)] = message
        elif value is not None:
            pairs.append((question, value))
    if errors:
        raise ValidationError(errors)
    return pairs


def _store_answers(registration: Registration, pairs: Sequence[tuple[EventQuestion, Any]]) -> None:
    """Replace a registration's answers. The caller holds the registration's row lock.

    Args:
        registration: The registration the answers belong to.
        pairs: The checked (question, value) pairs to store.
    """
    RegistrationAnswer.objects.filter(registration=registration).delete()
    RegistrationAnswer.objects.bulk_create(
        RegistrationAnswer(registration=registration, question=question, value=value)
        for question, value in pairs
    )


@transaction.atomic
def register_for_event(
    event: Event,
    user: User,
    *,
    answers: Mapping[str, Any] | None = None,
) -> Registration:
    """Register a user for an event, or put them on its waitlist when it is full.

    A seat is taken by REGISTERED and OFFERED rows. Waitlisted people are promoted before a new
    registration is judged, so a newcomer cannot take a seat that a waiting person is owed.

    Args:
        event: Target Event to register for.
        user: Active User attending the event.
        answers: Answers keyed by question id. Every required question must be answered. A
            re-registration after a cancellation replaces the earlier answers.

    Returns:
        The user's Registration, in REGISTERED, WAITLISTED or OFFERED status.

    Raises:
        PermissionDenied: If user is inactive or erased, or cannot view the event.
        ValidationError: If the event is not published, or it is full and has no waitlist, or
            an answer is missing or invalid (keyed by question id).
    """
    if not getattr(user, "is_active", True):
        raise PermissionDenied("Inactive users cannot register for events.")
    # The user row comes before the event row. An erasure of this user cannot commit between the
    # check and the seat, and a registration that waits behind it is refused.
    lock_user_for_write(user, "Inactive users cannot register for events.")
    locked_event = Event.objects.select_for_update().select_related("organization").get(pk=event.pk)
    if not can_view_event(user, locked_event):
        raise PermissionDenied("You cannot register for this event.")
    registration = (
        Registration.objects.select_for_update(of=("self",))
        .select_related("user", "event")
        .filter(event=locked_event, user=user)
        .first()
    )
    if registration and registration.status in _LIVE_STATUSES:
        # Sending the request again never moves a waiting person to the back of the queue.
        return registration
    if locked_event.status != Event.Status.PUBLISHED:
        raise ValidationError("This event is not open for registration.")
    # Answers are checked before any seat or reminder changes, so a refused RSVP changes nothing.
    answer_pairs = _checked_answers(list(locked_event.questions.all()), answers)
    if registration is not None:
        # A row coming back from CANCELLED keeps the reminders of its earlier registration. Drop
        # them, so this registration gets its own reminders.
        ReminderDispatch.objects.filter(registration=registration).delete()

    now = timezone.now()
    _promote_waitlist(locked_event)
    if not _seat_available(locked_event):
        if not locked_event.waitlist_enabled:
            raise ValidationError("This event is full.")
        if locked_event.ends_at <= now:
            raise ValidationError("This event has ended.")
        if registration is None:
            registration = Registration(event=locked_event, user=user)
        registration.status = Registration.Status.WAITLISTED
        registration.waitlisted_at = now
        registration.cancelled_by = None
        registration.cancelled_at = None
        registration.offer_expires_at = None
        registration.save()
        _store_answers(registration, answer_pairs)
        _announce_registration(registration, "registration.created")
        return registration

    if registration is None:
        registration = Registration(event=locked_event, user=user)
    registration.status = Registration.Status.REGISTERED
    registration.cancelled_by = None
    registration.cancelled_at = None
    registration.waitlisted_at = None
    registration.offer_expires_at = None
    registration.registered_at = now
    registration.save()
    _store_answers(registration, answer_pairs)
    _announce_registration(registration, "registration.created")
    notify_many(
        [registration.user],
        NotificationKind.REGISTRATION_CONFIRMED,
        title=f"You are registered for {locked_event.title}",
        body=f"Your place at {locked_event.title} is confirmed.",
        url=f"/events/{locked_event.pk}",
        organization=locked_event.organization,
        event=locked_event,
        email_subject=f"{locked_event.title}: registration confirmed",
        email_body=f"{locked_event.title} ({locked_event.starts_at.isoformat()}) — "
        "registration confirmed.",
    )
    return registration


@transaction.atomic
def cancel_registration(actor: User, registration: Registration) -> Registration:
    """Cancel a live registration: a seat, a waitlist place, or an open offer.

    Cancelling a seat (REGISTERED or OFFERED) promotes the next waitlisted person. Leaving the
    waitlist sends no email, because nothing the person had was lost.

    Args:
        actor: User cancelling the registration (attendee or manager).
        registration: Target Registration to cancel.

    Returns:
        Cancelled Registration instance.

    Raises:
        PermissionDenied: If actor lacks authority to cancel.
        ValidationError: If the parent event is already cancelled.
    """
    event = Event.objects.select_for_update().get(pk=registration.event_id)
    locked = (
        Registration.objects.select_for_update(of=("self",))
        .select_related("event", "user")
        .get(pk=registration.pk)
    )
    if locked.status == Registration.Status.CANCELLED:
        return locked
    if locked.user_id != getattr(actor, "pk", None) and not can_manage_event(actor, event):
        raise PermissionDenied("You cannot cancel this registration.")
    if event.status == Event.Status.CANCELLED:
        raise ValidationError("Cancelled events cannot change registrations.")
    previous = locked.status
    locked.status = Registration.Status.CANCELLED
    locked.cancelled_by = actor
    locked.cancelled_at = timezone.now()
    locked.waitlisted_at = None
    locked.offer_expires_at = None
    locked.save()
    ReminderDispatch.objects.filter(registration=locked).delete()
    _announce_registration(locked, "registration.cancelled")
    if previous == Registration.Status.REGISTERED:
        notify_many(
            [locked.user],
            NotificationKind.REGISTRATION_CANCELLED,
            title=f"Registration cancelled: {event.title}",
            body=f"Your registration for {event.title} was cancelled.",
            url=f"/events/{event.pk}",
            organization=event.organization,
            event=event,
            email_subject=f"{event.title}: registration cancelled",
            email_body=f"{event.title} ({event.starts_at.isoformat()}) — registration cancelled.",
        )
    if previous in (Registration.Status.REGISTERED, Registration.Status.OFFERED):
        _promote_waitlist(event)
    return locked


def _event_zone(event: Event) -> ZoneInfo:
    """Return the event's own timezone, or UTC when its stored name is not usable.

    Args:
        event: Event whose ``timezone`` field is read.

    Returns:
        A ``ZoneInfo`` for the event's zone.
    """
    try:
        return ZoneInfo(event.timezone)
    except (ValueError, KeyError, OSError):
        return ZoneInfo("UTC")


def _seats_held(event: Event, *, exclude_pk: UUID | None = None) -> int:
    """Count seats in use: REGISTERED rows plus outstanding OFFERED rows.

    Args:
        event: Target Event.
        exclude_pk: Registration primary key to leave out, such as the claimant's own offer.

    Returns:
        Number of seats that are taken or reserved.
    """
    held = Registration.objects.filter(
        event=event,
        status__in=(Registration.Status.REGISTERED, Registration.Status.OFFERED),
    )
    if exclude_pk is not None:
        held = held.exclude(pk=exclude_pk)
    return held.count()


def _seat_available(event: Event, *, exclude_pk: UUID | None = None) -> bool:
    """Tell whether one more seat can be taken, counting reserved offers as taken.

    Args:
        event: Locked Event.
        exclude_pk: Registration whose own seat should not count against it.

    Returns:
        True for uncapped events, otherwise True when held seats are below capacity.
    """
    if event.capacity is None:
        return True
    return _seats_held(event, exclude_pk=exclude_pk) < event.capacity


def _seat_offer_holders(event: Event, now: datetime) -> int:
    """Seat everyone holding an offer once the event has no capacity limit.

    With no limit an offer holds no seat back, so it is simply a registration. The caller holds
    the Event row lock.

    Args:
        event: Locked Event, with ``organization`` loaded for the access check.
        now: Reference time for the registration.

    Returns:
        Number of offer holders seated.
    """
    holders = (
        Registration.objects.select_for_update(of=("self",))
        .select_related("user", "event__organization")
        .filter(
            event=event,
            status=Registration.Status.OFFERED,
            user__is_active=True,
            user__deleted_at__isnull=True,
        )
        .order_by("offer_expires_at", "pk")
    )
    seated = 0
    for registration in holders:
        if not can_view_event(registration.user, event):
            continue
        registration.status = Registration.Status.REGISTERED
        registration.registered_at = now
        registration.waitlisted_at = None
        registration.offer_expires_at = None
        registration.save()
        _notify_waitlist_promoted(registration.user, event)
        seated += 1
    return seated


def _promote_waitlist(event: Event, *, now: datetime | None = None) -> int:
    """Give free seats to the oldest waitlisted people who can still see the event.

    The caller must hold the Event row lock. Rows are locked in queue order and their status is
    changed directly, so this never re-enters register_for_event, which locks the User row.
    A seat goes straight to REGISTERED when the mode is ``auto``, when the event has no capacity
    limit, or when it has started. Otherwise, in ``offer`` mode, the person becomes OFFERED until
    ``offer_expires_at``. A waitlisted person who has lost access to the event (for example a
    members-only event after they leave the club) keeps their place but is skipped. When the event
    has no capacity limit, people holding an open offer are seated too, since an offer then holds
    nothing back. Open offers are first clamped to the start, so one can never outlast the event.
    Nothing else happens for an event that is not published or has ended.

    Args:
        event: Locked Event, with ``organization`` loaded for the access and notification checks.
        now: Reference time for the end check and offer deadline. Defaults to the current time.

    Returns:
        Number of people seated from the waitlist or from an open offer.
    """
    now = now or timezone.now()
    if event.status != Event.Status.PUBLISHED or event.ends_at <= now:
        return 0
    # An open offer cannot outlast the event. Moving the start earlier must pull offers in with it,
    # and this runs before the full-event check, because a full event is when offers are open.
    Registration.objects.filter(
        event=event,
        status=Registration.Status.OFFERED,
        offer_expires_at__gt=event.starts_at,
    ).update(offer_expires_at=event.starts_at)
    seated = 0
    free: int | None = None
    if event.capacity is not None:
        free = event.capacity - _seats_held(event)
        if free <= 0:
            return 0
    else:
        seated = _seat_offer_holders(event, now)
    queue = (
        Registration.objects.select_for_update(of=("self",))
        .select_related("user", "event__organization")
        .filter(
            event=event,
            status=Registration.Status.WAITLISTED,
            user__is_active=True,
            user__deleted_at__isnull=True,
        )
        .order_by("waitlisted_at", "pk")
    )
    candidates: list[Registration] = []
    for registration in queue:
        if free is not None and len(candidates) >= free:
            break
        if can_view_event(registration.user, event):
            candidates.append(registration)
    holds_offer = (
        event.waitlist_mode == Event.WaitlistMode.OFFER
        and event.capacity is not None
        and event.starts_at > now
    )
    offer_expires_at = min(now + timedelta(hours=event.offer_hours), event.starts_at)
    for registration in candidates:
        if holds_offer:
            registration.status = Registration.Status.OFFERED
            registration.offer_expires_at = offer_expires_at
            registration.waitlisted_at = None
            registration.save()
            _notify_waitlist_offer(registration.user, event, offer_expires_at)
        else:
            registration.status = Registration.Status.REGISTERED
            registration.registered_at = now
            registration.waitlisted_at = None
            registration.offer_expires_at = None
            registration.save()
            _notify_waitlist_promoted(registration.user, event)
    return seated + len(candidates)


def event_link(event: Event) -> str:
    """Return the event's absolute page URL when a public base URL is configured.

    Args:
        event: Event to link to.

    Returns:
        The URL, or an empty string when ``ENGAGE_PUBLIC_BASE_URL`` is not set.
    """
    base = str(getattr(settings, "ENGAGE_PUBLIC_BASE_URL", "") or "").rstrip("/")
    return f"{base}/events/{event.pk}" if base else ""


def viewer_waitlist_position(event: Event, user: User | AnonymousUser | object) -> int | None:
    """Return the caller's waitlist place on an event, or None when they are not waiting.

    Args:
        event: Target Event.
        user: Viewing user.

    Returns:
        The 1-based position, or None.
    """
    if not isinstance(user, User):
        return None
    registration = Registration.objects.filter(
        event=event, user=user, status=Registration.Status.WAITLISTED
    ).first()
    return waitlist_position(registration) if registration is not None else None


def _notify_waitlist_promoted(user: User, event: Event) -> None:
    """Tell a waitlisted person that they now have a registered place.

    Args:
        user: The promoted attendee.
        event: The Event, with its organization loaded.
    """
    link = event_link(event)
    body = f"A place opened up and you are now registered for {event.title}."
    notify(
        user,
        NotificationKind.WAITLIST_PROMOTED,
        title=f"You are registered for {event.title}",
        body=body,
        url=f"/events/{event.pk}",
        organization=event.organization,
        event=event,
        email_subject=f"{event.title}: you have a place",
        email_body=body + (f"\n\nEvent page: {link}" if link else ""),
    )


def _notify_waitlist_offer(user: User, event: Event, expires_at: datetime) -> None:
    """Offer a spot to a waitlisted person and tell them when the offer ends.

    Args:
        user: The waitlisted attendee.
        event: The Event, with its organization loaded.
        expires_at: Instant the offer lapses.
    """
    zone = _event_zone(event)
    deadline = f"{expires_at.astimezone(zone):%a %d %b, %H:%M} {zone.key}"
    link = event_link(event)
    body = (
        f"A spot opened at {event.title}. Claim it by {deadline}, or it goes to the next "
        "person on the waitlist."
    )
    notify(
        user,
        NotificationKind.WAITLIST_OFFER,
        title=f"A spot is available at {event.title}",
        body=body,
        url=f"/events/{event.pk}",
        organization=event.organization,
        event=event,
        email_subject=f"{event.title}: claim your spot",
        email_body=body + (f"\n\nEvent page: {link}" if link else ""),
    )


def waitlist_position(registration: Registration) -> int | None:
    """Return a waitlisted person's place in the queue, counting from 1.

    Args:
        registration: Registration to place.

    Returns:
        The position, or None when the registration is not on the waitlist.
    """
    if registration.status != Registration.Status.WAITLISTED or registration.waitlisted_at is None:
        return None
    ahead = Registration.objects.filter(
        event_id=registration.event_id,
        status=Registration.Status.WAITLISTED,
        waitlisted_at__isnull=False,
    ).filter(
        Q(waitlisted_at__lt=registration.waitlisted_at)
        | Q(waitlisted_at=registration.waitlisted_at, pk__lt=registration.pk)
    )
    return ahead.count() + 1


@transaction.atomic
def claim_offer(user: User, event: Event) -> Registration:
    """Turn the caller's offered spot into a registration.

    The offer must still be open and the event must have a free seat once the claimant's own
    reservation is set aside. An expired offer is refused here and released by the expiry step.

    Args:
        user: Active attendee holding the offer.
        event: Target Event.

    Returns:
        The REGISTERED Registration.

    Raises:
        PermissionDenied: If the user is inactive.
        ValidationError: If there is no offer, it has expired, or the seat has gone.
    """
    if not getattr(user, "is_active", True):
        raise PermissionDenied("Inactive users cannot register for events.")
    lock_user_for_write(user, "Inactive users cannot register for events.")
    locked_event = Event.objects.select_for_update().select_related("organization").get(pk=event.pk)
    registration = (
        Registration.objects.select_for_update(of=("self",))
        .select_related("user", "event__organization")
        .filter(event=locked_event, user=user)
        .first()
    )
    if registration is None or registration.status != Registration.Status.OFFERED:
        raise ValidationError("There is no spot waiting for you to claim.")
    now = timezone.now()
    expires_at = registration.offer_expires_at
    if (
        locked_event.status != Event.Status.PUBLISHED
        or expires_at is None
        or expires_at <= now
        or locked_event.starts_at <= now
    ):
        raise ValidationError("This offer has expired. The spot has gone to the next person.")
    if not can_view_event(user, locked_event):
        raise ValidationError("You can no longer see this event, so the spot cannot be claimed.")
    # The claimant's own reservation is an OFFERED row, so only confirmed seats are compared.
    if locked_event.capacity is not None and (
        _active_registration_count(locked_event) >= locked_event.capacity
    ):
        raise ValidationError("This spot is no longer available.")
    registration.status = Registration.Status.REGISTERED
    registration.registered_at = now
    registration.waitlisted_at = None
    registration.offer_expires_at = None
    registration.save()
    notify_many(
        [registration.user],
        NotificationKind.REGISTRATION_CONFIRMED,
        title=f"You are registered for {locked_event.title}",
        body=f"Your place at {locked_event.title} is confirmed.",
        url=f"/events/{locked_event.pk}",
        organization=locked_event.organization,
        event=locked_event,
        email_subject=f"{locked_event.title}: registration confirmed",
        email_body=f"{locked_event.title} ({locked_event.starts_at.isoformat()}) — "
        "registration confirmed.",
    )
    return registration


def _log_item_failure(step: str, item: UUID, exc: Exception) -> None:
    """Log one item a worker step could not finish, so the step carries on with the others.

    As in the worker, the ERROR line names only the exception class. The traceback, which can
    include the message, goes to DEBUG.

    Args:
        step: Worker step name for the log line.
        item: Primary key of the series or event that failed.
        exc: The exception that was raised.
    """
    logger.error("Worker %s skipped %s (%s)", step, item, type(exc).__name__)
    logger.debug("Worker %s traceback for %s", step, item, exc_info=exc)


def expire_waitlist_offers(*, now: datetime | None = None) -> int:
    """Expire offers whose claim window has passed, then offer the seat to the next person.

    Runs from the worker loop. Candidate events are found without locks. Each event is then
    handled in its own transaction by ``_expire_event_offers``. An event that fails is logged and
    skipped, so the other events still expire, and it is retried on the next pass.

    Args:
        now: Optional reference time. Defaults to the current time.

    Returns:
        Number of offers that expired in this call.
    """
    current = now or timezone.now()
    event_ids = list(
        Registration.objects.filter(
            status=Registration.Status.OFFERED,
            offer_expires_at__lte=current,
        )
        .order_by()
        .values_list("event_id", flat=True)
        .distinct()[:WAITLIST_OFFER_BATCH_SIZE]
    )
    expired = 0
    for event_id in event_ids:
        try:
            expired += _expire_event_offers(event_id, current)
        except Exception as exc:
            _log_item_failure("expire_waitlist_offers", event_id, exc)
    return expired


@transaction.atomic
def _expire_event_offers(event_id: UUID, current: datetime) -> int:
    """Cancel one event's lapsed offers under its lock, then offer the freed seats on.

    Args:
        event_id: Primary key of the event.
        current: Reference time for the expiry check.

    Returns:
        Number of offers that expired.
    """
    locked_event = Event.objects.select_for_update().get(pk=event_id)
    stale = list(
        Registration.objects.select_for_update(of=("self",)).filter(
            event=locked_event,
            status=Registration.Status.OFFERED,
            offer_expires_at__lte=current,
        )
    )
    for registration in stale:
        registration.status = Registration.Status.CANCELLED
        registration.cancelled_at = current
        registration.cancelled_by = None
        registration.offer_expires_at = None
        registration.waitlisted_at = None
        registration.save()
    if stale:
        _promote_waitlist(locked_event, now=current)
    return len(stale)


def _seat_waiting_registration(actor: User, event: Event, registration: Registration) -> None:
    """Move a waitlisted or offered person into a seat because a manager checked them in.

    A manager cannot seat someone past a full event. Raise the capacity first, which promotes the
    queue in order. The move is audited.

    Args:
        actor: Acting manager user.
        event: Locked Event.
        registration: Locked WAITLISTED or OFFERED Registration.

    Raises:
        ValidationError: If no seat is free for this person.
    """
    if not registration.user.is_active or registration.user.deleted_at is not None:
        raise ValidationError("This account cannot take a place.")
    if not _seat_available(event, exclude_pk=registration.pk):
        raise ValidationError("This event is full. Raise its capacity to seat this person.")
    previous = registration.status
    registration.status = Registration.Status.REGISTERED
    registration.registered_at = timezone.now()
    registration.waitlisted_at = None
    registration.offer_expires_at = None
    registration.save()
    record(
        "registration.promoted",
        registration,
        actor=actor,
        organization=event.organization,
        changes={
            "status": [previous, Registration.Status.REGISTERED],
            "reason": "checked_in_by_manager",
            "event_id": str(event.pk),
        },
    )


@transaction.atomic
def check_in_registration(
    actor: User,
    registration: Registration,
    *,
    checked_in_at: datetime | None = None,
    seat_waiting: bool = True,
) -> Attendance:
    """Mark an attendee as checked in by an event manager.

    Args:
        actor: Event manager performing check-in.
        registration: Active Registration model instance.
        checked_in_at: Optional check-in timestamp.
        seat_waiting: Whether a waitlisted or offered person may be seated by this check-in.

    Returns:
        Attendance model instance.

    Raises:
        ValidationError: If registration is not active or attendance was voided.
    """
    locked_event = Event.objects.select_for_update(of=("self",)).get(pk=registration.event_id)
    locked = (
        Registration.objects.select_for_update(of=("self",))
        .select_related("event__organization")
        .get(pk=registration.pk)
    )
    _require_event_manager(actor, locked.event)
    if locked.status in Registration.WAITING_STATUSES and seat_waiting:
        _seat_waiting_registration(actor, locked_event, locked)
    elif locked.status != Registration.Status.REGISTERED:
        raise ValidationError("Only active registrations can check in.")
    attendance, created = Attendance.objects.select_for_update(of=("self",)).get_or_create(
        registration=locked
    )
    if attendance.is_voided:
        raise ValidationError("Voided attendance must be restored explicitly.")
    now = timezone.now()
    first_check_in = created or attendance.checked_in_at is None
    attendance.checked_in_at = checked_in_at or now
    attendance.time_is_assumed = False
    attendance.checked_in_by = actor
    attendance.save()
    if first_check_in:
        _announce_attendance(
            attendance,
            event_id=locked.event_id,
            user_id=locked.user_id,
            event_type="attendance.recorded",
        )
    enqueue_attendance_score_sync(
        locked_event,
        locked.user_id,
        target_state=AgsScoreJob.TargetState.PRESENT,
        now=now,
    )
    return attendance


CHECKIN_REFUSED = "Invalid check-in PIN."
CHECKIN_CODE_REFUSED = "This code has expired or is not valid. Scan the screen again."
CHECKIN_CODE_EXPIRED = "This code has expired. Scan the code again."
CHECKIN_NOT_GENERATED = "Generate the check-in PIN and code for this event first."
CHECKIN_NEEDS_RSVP = "Answer the event's questions first: RSVP from the event page."
PASS_REFUSED = "This pass is not valid for this event. Ask the attendee to open their pass again."
CHECKIN_OPENS_BEFORE_START = timedelta(minutes=30)
CHECKIN_MAX_FAILURES = 5
CHECKIN_EVENT_MAX_FAILURES = 50
CHECKIN_FAILURE_WINDOW = timedelta(minutes=10)


def _normalise_pin(value: object) -> str:
    """Return a submitted PIN as ASCII digits, or an empty string if malformed.

    Args:
        value: Raw PIN from the request body (string or JSON number).

    Returns:
        Stripped ASCII digit string, or "" when the value is not a PIN.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        value = f"{value:0{CHECKIN_PIN_LENGTH}d}"  # JSON numbers drop leading zeros.
    text = str(value).strip()
    return text if text.isascii() and text.isdigit() else ""


def _pin_matches(expected: str, value: object) -> bool:
    """Compare a submitted PIN against the event PIN in constant time.

    Args:
        expected: Decrypted event PIN.
        value: Raw submitted PIN.

    Returns:
        True only when both values are non-empty and equal.
    """
    given = _normalise_pin(value)
    return bool(expected and given) and secrets.compare_digest(expected.encode(), given.encode())


def _code_matches(event: Event, code: object, now: datetime, *, recent: bool = False) -> bool:
    """Compare a submitted room code with the accepted codes, or with the recent ones.

    Every candidate is always compared, so the answer does not depend on which one matched.

    Args:
        event: Target Event; its secret is decrypted here.
        code: Raw submitted code.
        now: Aware instant of the attempt.
        recent: Compare with the codes of the last ``RECENT_WINDOWS`` windows instead of the
            accepted current and previous windows.

    Returns:
        True only when the code is well formed and equals one of the candidate codes.
    """
    given = checkin.normalise_code(code)
    secret = _checkin_secret_bytes(event)
    if not given or not secret:
        return False
    candidates = (
        checkin.recent_codes(secret, now) if recent else checkin.accepted_codes(secret, now)
    )
    matches = [
        secrets.compare_digest(candidate.encode(), given.encode()) for candidate in candidates
    ]
    return any(matches)


def _credential_matches(event: Event, *, pin: object, code: object | None, now: datetime) -> bool:
    """Check the submitted credential: a room code when one is sent, otherwise the PIN.

    Args:
        event: Target Event.
        pin: Raw submitted PIN, used when no code is sent.
        code: Raw submitted room code, or None.
        now: Aware instant of the attempt.

    Returns:
        True when the credential matches the event.
    """
    if code is not None:
        return _code_matches(event, code, now)
    return _pin_matches(revealed_checkin_pin(event), pin)


def _attempt_self_check_in(
    user: User, event: Event, *, pin: object, code: object | None
) -> Attendance | None:
    """Attempt a self-check-in under row locks, returning None when refused.

    Failed PINs and codes are counted per attendee and event and persisted by the caller before
    the refusal is raised, so repeated guesses cannot roll their own counter back. A per-event
    cap across all attendees stops many accounts from jointly guessing the PIN or code. A code
    from the last few minutes is answered as expired and is not counted, so old scans cannot use up
    the cap.

    Args:
        user: Authenticated attendee User.
        event: Target Event.
        pin: Submitted PIN, used when no code is sent.
        code: Submitted room code, or None.

    Returns:
        Attendance record on success, or None for any refusal the caller must report generically.

    Raises:
        ValidationError: If the check-in window is closed (only after authorization), the event
            needs answers first (only after the code matched), or the room code was on the screen
            in the last few minutes.
    """
    locked = (
        Event.objects.select_for_update(of=("self",))
        .select_related("organization")
        .get(pk=event.pk)
    )
    registration = (
        Registration.objects.select_for_update(of=("self",)).filter(event=locked, user=user).first()
    )
    is_registered = registration is not None and registration.is_active
    if (
        locked.status != Event.Status.PUBLISHED
        or not can_view_event(user, locked)
        or (locked.capacity is not None and not is_registered)
        or (registration is not None and registration.status in Registration.WAITING_STATUSES)
    ):
        return None
    now = timezone.now()
    if not locked.starts_at - CHECKIN_OPENS_BEFORE_START <= now < locked.ends_at:
        raise ValidationError(
            "Check-in opens 30 minutes before the event starts and closes when it ends."
        )
    # The event row lock serialises every attempt, so this total is exact across accounts.
    recent_failures = (
        CheckInAttempt.objects.filter(
            event=locked, window_start__gt=now - CHECKIN_FAILURE_WINDOW
        ).aggregate(total=Sum("failed_count"))["total"]
        or 0
    )
    if recent_failures > CHECKIN_EVENT_MAX_FAILURES:
        return None
    attempt, _ = CheckInAttempt.objects.select_for_update().get_or_create(event=locked, user=user)
    in_failure_window = (
        attempt.window_start is not None and now - attempt.window_start < CHECKIN_FAILURE_WINDOW
    )
    if in_failure_window and attempt.failed_count >= CHECKIN_MAX_FAILURES:
        return None
    if not _credential_matches(locked, pin=pin, code=code, now=now):
        if code is not None and _code_matches(locked, code, now, recent=True):
            # The code was on the screen moments ago. That is not a guess, so it is not counted.
            raise ValidationError(CHECKIN_CODE_EXPIRED)
        if not in_failure_window:
            attempt.window_start = now
            attempt.failed_count = 0
        attempt.failed_count += 1
        attempt.save(update_fields=["failed_count", "window_start"])
        return None

    if not is_registered:
        if event_needs_answers(locked):
            # Only the RSVP page collects answers. Checked after the code matched, so it reveals
            # nothing to someone who has not shown the screen.
            raise ValidationError(CHECKIN_NEEDS_RSVP)
        registration = register_for_event(locked, user)
        if registration.status != Registration.Status.REGISTERED:
            return None
    attendance, created = Attendance.objects.select_for_update(of=("self",)).get_or_create(
        registration=registration
    )
    if attendance.is_voided:
        raise ValidationError("Voided attendance must be restored explicitly.")
    first_check_in = created or attendance.checked_in_at is None
    if not attendance.checked_in_at:
        attendance.checked_in_at = now
    attendance.checked_in_by = user
    attendance.save()
    if first_check_in:
        _announce_attendance(
            attendance,
            event_id=locked.pk,
            user_id=user.pk,
            event_type="attendance.recorded",
        )
    enqueue_attendance_score_sync(
        locked,
        user.pk,
        target_state=AgsScoreJob.TargetState.PRESENT,
        now=now,
    )
    return attendance


def self_check_in(
    user: User, event: Event, pin: object = None, *, code: object = None
) -> Attendance:
    """Allow an attendee to self-check-in with the event PIN or the room code on screen.

    Authorization runs before the credential is compared, and every refusal raises the same
    generic error, so responses do not reveal whether the credential or the access rule failed.

    Args:
        user: Authenticated attendee User.
        event: Target Event.
        pin: Submitted PIN (string or JSON number), used when no code is given.
        code: Submitted room code from the event's QR screen, in place of the PIN.

    Returns:
        Attendance record with check-in timestamp.

    Raises:
        PermissionDenied: If user is unauthenticated, inactive, or erased.
        ValidationError: If both a PIN and a code are sent, or the check-in is refused or closed.
    """
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", True):
        raise PermissionDenied("Authentication required to check in.")
    if pin is not None and code is not None:
        raise ValidationError("Send either a check-in code or a PIN, not both.")
    with transaction.atomic():
        # Self check-in can create a seat through register_for_event, and it locks the event
        # before that call. Taking the user row first keeps the User, Event order for it too.
        lock_user_for_write(user, "Authentication required to check in.")
        attendance = _attempt_self_check_in(user, event, pin=pin, code=code)
    if attendance is None:
        raise ValidationError(CHECKIN_REFUSED if code is None else CHECKIN_CODE_REFUSED)
    return attendance


@dataclass(frozen=True)
class CheckInDisplay:
    """The room code and PIN an officer presents on screen.

    Attributes:
        code: Current room code.
        pin: Six-digit self-check-in PIN.
        seconds_remaining: Seconds until the room code rotates.
    """

    code: str
    pin: str
    seconds_remaining: int


def current_checkin_display(actor: User, event: Event) -> CheckInDisplay:
    """Return the room code and PIN to present for an event (event managers only).

    Args:
        actor: Acting manager user.
        event: Target Event.

    Returns:
        The current code, the PIN and the seconds until the code rotates.

    Raises:
        PermissionDenied: If actor cannot manage the event organization.
        ValidationError: If the event is not published, or no PIN or secret is stored yet.
    """
    _require_event_manager(actor, event)
    if event.status != Event.Status.PUBLISHED:
        raise ValidationError("Check-in codes are shown for published events only.")
    secret = _checkin_secret_bytes(event)
    pin = revealed_checkin_pin(event)
    if not secret or not pin:
        raise ValidationError(CHECKIN_NOT_GENERATED)
    now = timezone.now()
    code = checkin.code_for_window(secret, checkin.window_index(now))
    return CheckInDisplay(
        code=code,
        pin=pin,
        seconds_remaining=checkin.seconds_remaining(now),
    )


@dataclass(frozen=True)
class AttendeePass:
    """A signed pass an attendee shows at the door.

    Attributes:
        token: Signed pass token to render as a QR code.
        expires_at: Instant the pass stops being accepted (the event end).
    """

    token: str
    expires_at: datetime


def pass_for_registration(user: User, event: Event) -> AttendeePass:
    """Issue the pass for the caller's active registration.

    Args:
        user: Authenticated attendee User.
        event: Target Event.

    Returns:
        The pass token and when it expires.

    Raises:
        PermissionDenied: If the user has no active registration for the event.
        ValidationError: If the event is not published or has already ended.
    """
    registration = Registration.objects.filter(
        event=event, user=user, status=Registration.Status.REGISTERED
    ).first()
    if registration is None:
        raise PermissionDenied("Only registered attendees have a pass for this event.")
    if event.status != Event.Status.PUBLISHED:
        raise ValidationError("Passes are shown for published events only.")
    if timezone.now() >= event.ends_at:
        raise ValidationError("This event has ended, so its pass has expired.")
    token = checkin.issue_pass(registration.pk, event.pk, expires_at=int(event.ends_at.timestamp()))
    return AttendeePass(token=token, expires_at=event.ends_at)


def check_in_with_pass(actor: User, event: Event, token: object) -> Attendance:
    """Check in the attendee a scanned pass belongs to (event managers only).

    The pass must be signed, unexpired and issued for this event, and its registration must
    belong to the event. A voided attendance refuses the pass until it is restored, so a
    replayed pass cannot undo a void.

    Args:
        actor: Acting manager user.
        event: Event the officer is checking people in to.
        token: Raw pass token from the scanner.

    Returns:
        Attendance record with check-in timestamp.

    Raises:
        PermissionDenied: If actor cannot manage the event organization.
        ValidationError: If the pass is refused or the check-in itself is refused.
    """
    _require_event_manager(actor, event)
    claims = checkin.read_pass(token, timezone.now())
    if claims is None or claims.event_id != event.pk or timezone.now() >= event.ends_at:
        raise ValidationError(PASS_REFUSED)
    registration = Registration.objects.filter(pk=claims.registration_id, event=event).first()
    # Rows are reused on re-registration, so a pass issued earlier can name a row that now waits.
    # Only a seat can be checked in with a pass.
    if registration is None or registration.status != Registration.Status.REGISTERED:
        raise ValidationError(PASS_REFUSED)
    return check_in_registration(actor, registration, seat_waiting=False)


@transaction.atomic
def void_attendance(actor: User, attendance: Attendance) -> Attendance:
    """Void a recorded attendance check-in.

    Args:
        actor: Event manager voiding the check-in.
        attendance: Target Attendance record.

    Returns:
        Attendance record with voided timestamp.
    """
    event_id, registration_id = Attendance.objects.values_list(
        "registration__event_id", "registration_id"
    ).get(pk=attendance.pk)
    locked_event = Event.objects.select_for_update(of=("self",)).get(pk=event_id)
    Registration.objects.select_for_update(of=("self",)).get(pk=registration_id)
    locked = (
        Attendance.objects.select_for_update(of=("self",))
        .select_related("registration__event__organization", "registration__user")
        .get(pk=attendance.pk)
    )
    _require_event_manager(actor, locked.registration.event)
    if locked.voided_at is not None:
        return locked
    now = timezone.now()
    locked.voided_at = now
    locked.voided_by = actor
    locked.save()
    _announce_attendance(
        locked,
        event_id=locked.registration.event_id,
        user_id=locked.registration.user_id,
        event_type="attendance.voided",
    )
    enqueue_attendance_score_sync(
        locked_event,
        locked.registration.user_id,
        target_state=AgsScoreJob.TargetState.VOIDED,
        now=now,
    )
    record(
        "attendance.voided",
        locked,
        actor=actor,
        organization=locked.registration.event.organization,
        changes={
            "event_id": locked_event.pk,
            "event_title": locked_event.title,
            "user_id": locked.registration.user_id,
            "display_name": locked.registration.user.display_name,
        },
    )
    return locked


@transaction.atomic
def restore_attendance(actor: User, attendance: Attendance) -> Attendance:
    """Restore a previously voided attendance check-in.

    Args:
        actor: Event manager restoring the check-in.
        attendance: Voided Attendance record.

    Returns:
        Attendance record with void status cleared.
    """
    event_id, registration_id = Attendance.objects.values_list(
        "registration__event_id", "registration_id"
    ).get(pk=attendance.pk)
    locked_event = Event.objects.select_for_update(of=("self",)).get(pk=event_id)
    Registration.objects.select_for_update(of=("self",)).get(pk=registration_id)
    locked = (
        Attendance.objects.select_for_update(of=("self",))
        .select_related("registration__event__organization", "registration__user")
        .get(pk=attendance.pk)
    )
    _require_event_manager(actor, locked.registration.event)
    if locked.voided_at is None:
        return locked
    now = timezone.now()
    locked.voided_at = None
    locked.restored_at = now
    locked.restored_by = actor
    locked.save()
    _announce_attendance(
        locked,
        event_id=locked.registration.event_id,
        user_id=locked.registration.user_id,
        event_type="attendance.recorded",
    )
    enqueue_attendance_score_sync(
        locked_event,
        locked.registration.user_id,
        target_state=AgsScoreJob.TargetState.PRESENT,
        now=now,
    )
    record(
        "attendance.restored",
        locked,
        actor=actor,
        organization=locked.registration.event.organization,
        changes={
            "event_id": locked_event.pk,
            "event_title": locked_event.title,
            "user_id": locked.registration.user_id,
            "display_name": locked.registration.user.display_name,
        },
    )
    return locked


def discovery_events(
    queryset: QuerySet[Event],
    user: User | AnonymousUser | object,
    *,
    starts_from: datetime | None = None,
    starts_before: datetime | None = None,
    following: bool = False,
    interested: bool = False,
) -> QuerySet[Event]:
    """Narrow a visible-event queryset for the events list: date range, follows and interest.

    The queryset must already be limited to what the user may see, so these filters only narrow it.
    The date range is half-open: an event still running at ``starts_from`` is in, and one that
    starts at ``starts_before`` is out.

    Args:
        queryset: Events the user may see, from ``visible_events_for``.
        user: The requesting user.
        starts_from: Keep events that have not ended before this instant.
        starts_before: Keep events starting before this instant.
        following: Keep only events of clubs the user follows.
        interested: Keep only events the user marked interested.

    Returns:
        The narrowed queryset. Anonymous users match nothing for ``following`` or ``interested``.
    """
    if starts_from is not None:
        queryset = queryset.filter(ends_at__gte=starts_from)
    if starts_before is not None:
        queryset = queryset.filter(starts_at__lt=starts_before)
    viewer = user if isinstance(user, User) else None
    if viewer is None and (following or interested):
        return queryset.none()
    if following and viewer is not None:
        queryset = queryset.filter(
            organization__in=Follow.objects.filter(user=viewer).values("organization_id")
        )
    if interested and viewer is not None:
        queryset = queryset.filter(
            pk__in=EventInterest.objects.filter(user=viewer).values("event_id")
        )
    return queryset


def visible_events_for(user: User | AnonymousUser | object) -> QuerySet[Event]:
    """Return events the user may see.

    Published events follow audience and organization visibility. Cancelled events remain
    visible to anyone registered for them. Drafts, events waiting for review and cancelled events
    are visible only to the officers who run them: officers of the hosting club and of a co-host
    club. Those officers see every event they run, at any status. Staff see every event of an
    active organization. Course associations are discovery hints and never widen visibility.

    Args:
        user: The requesting user.

    Returns:
        QuerySet of visible Event records.
    """
    queryset = Event.objects.filter(organization__status=Organization.Status.ACTIVE)
    if not getattr(user, "is_authenticated", False):
        return queryset.filter(
            status=Event.Status.PUBLISHED,
            audience=Event.Audience.CAMPUS,
            organization__visibility=Organization.Visibility.LISTED,
        )
    if _is_staff(user):
        return queryset
    user_obj = user if isinstance(user, User) else None
    member_orgs = Membership.objects.filter(user=user_obj, state=Membership.State.ACTIVE).values(
        "organization"
    )
    organization_visible = Q(organization__visibility=Organization.Visibility.LISTED) | Q(
        organization__in=member_orgs
    )
    audience_visible = Q(audience=Event.Audience.CAMPUS) | Q(
        audience=Event.Audience.MEMBER, organization__in=member_orgs
    )
    registered = Q(pk__in=Registration.objects.filter(user=user_obj).values("event"))
    published = Q(status=Event.Status.PUBLISHED) | (Q(status=Event.Status.CANCELLED) & registered)
    managed = _manages_event_q(user_obj) if user_obj is not None else Q(pk__in=[])
    return queryset.filter((published & audience_visible & organization_visible) | managed)


def _grant_has_instructor_role(grant: LaunchGrant | object) -> bool:
    """Check whether a launch grant possesses instructor authority.

    Args:
        grant: Candidate launch grant.

    Returns:
        True if grant contains elevated instructor role, False otherwise.
    """
    return has_elevated_role(grant)


def _grant_is_valid(
    grant: LaunchGrant | object,
    actor: User | object,
    context: LTIContext | object,
    *,
    current_session_key: str | None,
) -> bool:
    """Check validity of a launch grant for context mutation.

    Args:
        grant: Launch grant to inspect.
        actor: Acting user.
        context: Target context.
        current_session_key: Active session key string.

    Returns:
        True if grant is valid and active, False otherwise.
    """
    return launch_grant_is_valid_for_context(
        grant,
        actor,
        context,
        current_session_key=current_session_key,
    )


@transaction.atomic
def associate_event(
    actor: User,
    context: LTIContext,
    event: Event,
    *,
    launch_grant: LaunchGrant | object | None = None,
    current_session_key: str | None = None,
    deep_link_session: object | None = None,
) -> ContextEvent:
    """Associate an event with an LTI course context for discovery.

    Args:
        actor: Acting instructor user.
        context: Target LTIContext.
        event: Target Event to associate.
        launch_grant: Active launch grant.
        current_session_key: Current session key.
        deep_link_session: Active DeepLinkSession if associating via deep linking.

    Returns:
        ContextEvent association record.

    Raises:
        PermissionDenied: If event is not visible or actor lacks instructor authority.
    """
    locked = Event.objects.select_for_update().select_related("organization").get(pk=event.pk)
    if locked.status != Event.Status.PUBLISHED or not can_view_event(actor, locked):
        raise PermissionDenied("Only currently visible published events can be associated.")
    if deep_link_session is not None:
        if (
            getattr(deep_link_session, "user_id", None) != getattr(actor, "pk", None)
            or getattr(deep_link_session, "context_id", None) != getattr(context, "pk", None)
            or getattr(deep_link_session, "is_expired", True)
            or getattr(deep_link_session, "is_consumed", False)
        ):
            raise PermissionDenied("A valid unexpired deep linking session is required.")
    elif (
        launch_grant is None
        or not _grant_is_valid(
            launch_grant,
            actor,
            context,
            current_session_key=current_session_key,
        )
        or not _grant_has_instructor_role(launch_grant)
    ):
        raise PermissionDenied("A valid instructor launch grant is required.")
    association, _ = ContextEvent.objects.get_or_create(
        context=context,
        event=locked,
        defaults={"created_by": actor if getattr(actor, "pk", None) else None},
    )
    return association


def _seal_calendar_token(raw_token: str) -> str:
    """Encrypt a calendar feed token so the link can be shown again, or leave it blank.

    Plaintext is never stored. Without a usable ENGAGE_SECRETS_KEY the link is shown only once,
    as it always was.

    Args:
        raw_token: The raw bearer token.

    Returns:
        The Fernet token, or "" when ENGAGE_SECRETS_KEY is missing or invalid.
    """
    try:
        return secret_store.encrypt(raw_token)
    except SecretStoreError as err:
        logger.warning("Calendar feed link not kept for showing again: %s", err.code)
        return ""


@transaction.atomic
def rotate_calendar_feed_token(user: User) -> tuple[str, CalendarFeedToken]:
    """Revoke active calendar tokens and issue a fresh feed token for the user.

    Args:
        user: Target User for whom the calendar feed token is issued.

    Returns:
        A tuple containing the raw bearer token string and the new CalendarFeedToken.
    """
    now = timezone.now()
    active_tokens = list(
        CalendarFeedToken.objects.select_for_update(of=("self",)).filter(
            user=user,
            revoked_at__isnull=True,
        )
    )
    for token in active_tokens:
        token.revoked_at = now
        token.token_encrypted = ""
        token.save(update_fields=["revoked_at", "token_encrypted"])

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    feed_token = CalendarFeedToken.objects.create(
        user=user,
        token_hash=token_hash,
        token_encrypted=_seal_calendar_token(raw_token),
    )
    return raw_token, feed_token


def revoke_calendar_feed_token(user: User) -> None:
    """Turn off the user's calendar feed link without issuing a new one.

    The old link returns 401 from then on. With no active link this does nothing. A single
    conditional UPDATE is atomic, so it needs no row lock.

    Args:
        user: The user whose active calendar feed link is turned off.
    """
    CalendarFeedToken.objects.filter(user=user, revoked_at__isnull=True).update(
        revoked_at=timezone.now(),
        token_encrypted="",
    )


def active_calendar_feed_token(user: User) -> CalendarFeedToken | None:
    """Return the user's active calendar feed token row, if there is one.

    Args:
        user: The user whose feed link is wanted.

    Returns:
        The active CalendarFeedToken, or None.
    """
    return CalendarFeedToken.objects.filter(user=user, revoked_at__isnull=True).first()


def revealed_calendar_feed_token(feed_token: CalendarFeedToken) -> str | None:
    """Return the raw feed token for a stored row, when its encrypted copy can be opened.

    Args:
        feed_token: An active CalendarFeedToken row.

    Returns:
        The raw bearer token, or None when no copy is stored, the keys cannot open it, or the
        copy does not match the stored hash. The caller then shows no URL.
    """
    if not feed_token.token_encrypted:
        return None
    try:
        raw_token = secret_store.decrypt(feed_token.token_encrypted)
    except SecretStoreError as err:
        logger.warning("Calendar feed link unavailable for token %s: %s", feed_token.pk, err.code)
        return None
    digest = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    if not secrets.compare_digest(digest, feed_token.token_hash):
        return None
    return raw_token


# Repeating events. A series holds the rule and the shared details; every date is an Event row, so
# RSVP, capacity, check-in, the attendance export and the calendar feed all see plain events.

SERIES_SCOPE_THIS = "this"
SERIES_SCOPE_FOLLOWING = "following"
SERIES_SCOPE_ALL = "all"
SERIES_SCOPES: frozenset[str] = frozenset(
    {SERIES_SCOPE_THIS, SERIES_SCOPE_FOLLOWING, SERIES_SCOPE_ALL}
)
# Shared details. They change for every date only under the "all" scope.
SERIES_TEMPLATE_FIELDS = (
    frozenset(
        {
            "title",
            "description",
            "category",
            "audience",
            "location",
            "capacity",
            "waitlist_enabled",
            "waitlist_mode",
            "offer_hours",
            "cover_id",
        }
    )
    | DETAIL_FIELDS
)
# The worker creates new dates once fewer than this many days of dates are left.
SERIES_HORIZON_LEAD = timedelta(days=14)
SERIES_EXTEND_BATCH = 100


def _zone_for(name: str) -> ZoneInfo:
    """Return the zone for an IANA name, or raise a field error.

    Args:
        name: IANA time zone name.

    Returns:
        The ``ZoneInfo``.

    Raises:
        ValidationError: If the name is not a known zone.
    """
    try:
        return ZoneInfo(name)
    except (ValueError, KeyError, OSError):
        raise ValidationError({"timezone": "Use a valid IANA timezone name."}) from None


def _parsed_rule(text: str) -> SeriesRule:
    """Parse a repeat rule, turning a refusal into a field error on ``rrule``.

    Args:
        text: Rule string from a request or the stored series.

    Returns:
        The validated rule.

    Raises:
        ValidationError: If the rule is outside the supported subset.
    """
    try:
        return parse_rule(text)
    except RecurrenceError as exc:
        raise ValidationError({"rrule": str(exc)}) from exc


def _series_instants(series: EventSeries, rule: SeriesRule | None = None) -> list[datetime]:
    """List every UTC instant a series produces, in order, within the hard cap.

    Args:
        series: The series whose ``dtstart_local`` and zone anchor the rule.
        rule: The parsed rule. Parsed from the stored string when omitted.

    Returns:
        The instants, oldest first.

    Raises:
        ValidationError: If the rule produces more than the cap of occurrences.
    """
    parsed = rule or _parsed_rule(series.rrule)
    zone = ZoneInfo(series.timezone)
    start = to_local(series.dtstart_local, zone)
    try:
        locals_ = local_occurrences(parsed, start)
    except RecurrenceError as exc:
        raise ValidationError({"rrule": str(exc)}) from exc
    return [to_instant(local, zone) for local in locals_]


def _audience_for(organization: Organization, audience: str | None) -> str:
    """Pick the audience an event gets when the caller did not choose one.

    Args:
        organization: Hosting organization.
        audience: Requested audience, or None for the default.

    Returns:
        The audience value to store.
    """
    if audience is not None:
        return audience
    if organization.kind == Organization.Kind.COURSE_SPACE:
        return Event.Audience.MEMBER
    return Event.Audience.CAMPUS


def _new_occurrence(series: EventSeries, instant: datetime) -> Event:
    """Build one occurrence row from the series template, as the series was published.

    A date of a series published under approval waits for review, so the background job cannot
    publish it around the review.

    Args:
        series: The series, with ``organization`` and ``created_by`` available.
        instant: The occurrence's start, which is also its identity.

    Returns:
        The saved Event row.
    """
    if series.published_at is None:
        status = Event.Status.DRAFT
    elif series.review_new_dates:
        status = Event.Status.PENDING_REVIEW
    else:
        status = Event.Status.PUBLISHED
    return Event.objects.create(
        organization=series.organization,
        creator=series.created_by,
        title=series.title,
        description=series.description,
        category=series.category,
        status=status,
        audience=series.audience,
        starts_at=instant,
        ends_at=instant + series.duration,
        timezone=series.timezone,
        location=series.location,
        online_url=series.online_url,
        accessibility_notes=series.accessibility_notes,
        free_food=series.free_food,
        capacity=series.capacity,
        waitlist_enabled=series.waitlist_enabled,
        waitlist_mode=series.waitlist_mode,
        offer_hours=series.offer_hours,
        checkin_pin=_seal_checkin_value(_new_checkin_pin()),
        checkin_secret=_seal_checkin_value(_new_checkin_secret()),
        cover_id=series.cover_id,
        series=series,
        series_original_start=instant,
    )


def _materialise(series: EventSeries, now: datetime) -> int:
    """Create the date rows inside the horizon that do not exist yet, and move the horizon on.

    Only dates after ``generated_until`` are created, so a date whose row was removed by a split
    or a cancel is never recreated. A series whose rule has nothing left stores None.

    Args:
        series: The series. The caller holds its row lock, or the series is new to this request.
        now: Current time. Dates that started before it are never created.

    Returns:
        Number of occurrence rows created.
    """
    instants = _series_instants(series)
    limit = upcoming_horizon(instants, now)
    floor = series.generated_until
    if limit is None:
        series.generated_until = None
        series.save(update_fields=["generated_until", "updated_at"])
        return 0
    existing = set(
        Event.objects.filter(series=series).values_list("series_original_start", flat=True)
    )
    created = 0
    for instant in instants:
        if instant < now or instant > limit or (floor is not None and instant <= floor):
            continue
        if instant in existing:
            continue
        _new_occurrence(series, instant)
        created += 1
    if instants[-1] <= limit:
        series.generated_until = None
    elif floor is None or limit > floor:
        series.generated_until = limit
    series.save(update_fields=["generated_until", "updated_at"])
    return created


def _lock_series(actor: User, series_pk: UUID, *, active: bool) -> EventSeries:
    """Lock a series row for a change, after checking the actor may manage its club.

    The series row is locked before any event row. It is locked alone (``of=("self",)``), so the
    organization is not locked ahead of the events, which ``update_event`` locks after the event.

    Args:
        actor: Acting user.
        series_pk: Primary key of the series.
        active: When True, a cancelled series is refused.

    Returns:
        The locked EventSeries.

    Raises:
        PermissionDenied: If the actor cannot manage the series' club.
        ValidationError: If ``active`` and the series is cancelled.
    """
    locked = EventSeries.objects.select_for_update(of=("self",)).get(pk=series_pk)
    if not can_manage_organization(actor, locked.organization):
        raise PermissionDenied("You cannot change this series.")
    if active and locked.status == EventSeries.Status.CANCELLED:
        raise ValidationError("This series is cancelled.")
    return locked


def _series_occurrence(series: EventSeries, occurrence_id: UUID | None) -> Event:
    """Fetch one date of a series, refusing a date from another series.

    Args:
        series: The series the date must belong to.
        occurrence_id: The event primary key sent by the caller.

    Returns:
        The occurrence Event.

    Raises:
        ValidationError: If the id is missing or is not a date of this series.
    """
    occurrence = None
    if occurrence_id is not None:
        occurrence = Event.objects.filter(pk=occurrence_id, series=series).first()
    if occurrence is None:
        raise ValidationError({"occurrence": "Choose a date that belongs to this series."})
    return occurrence


def _lock_organization(organization_pk: UUID) -> None:
    """Lock a club row before its event images, so every path takes them in one order.

    ``update_event`` locks the club with the event, so a single-date change takes the club and
    then its image. Event creation and series changes take the club before the image too. Taking
    the image first would let two of these paths wait on each other.

    Args:
        organization_pk: Primary key of the club.
    """
    list(
        Organization.objects.select_for_update()
        .filter(pk=organization_pk)
        .values_list("pk", flat=True)
    )


def _lock_dates(dates: QuerySet[Event]) -> None:
    """Lock the dates of a series change in primary key order, before any ``update_event`` call.

    ``update_event`` locks a date and then its organization. Locking every date a change touches
    first, in one order, means no transaction holds the organization while it waits for a date.

    Args:
        dates: The dates to lock. Only the event rows are locked, not their organization.
    """
    list(dates.select_for_update(of=("self",)).order_by("pk").values_list("pk", flat=True))


def _series_rows(
    series: EventSeries,
    *,
    from_original: datetime | None = None,
    starts_after: datetime | None = None,
    pk: UUID | None = None,
    include_cancelled: bool = False,
) -> list[Event]:
    """Lock and list the dates of a series that match a filter, cancelled ones excluded by default.

    Args:
        series: The locked series.
        from_original: Keep dates whose original start is at or after this instant.
        starts_after: Keep dates that start after this instant.
        pk: Keep only the date with this primary key.
        include_cancelled: Keep cancelled dates too. They hold their place in a series.

    Returns:
        The locked rows, oldest original start first.
    """
    rows = Event.objects.select_for_update(of=("self",)).filter(series=series)
    if not include_cancelled:
        rows = rows.exclude(status=Event.Status.CANCELLED)
    if from_original is not None:
        rows = rows.filter(series_original_start__gte=from_original)
    if starts_after is not None:
        rows = rows.filter(starts_at__gt=starts_after)
    if pk is not None:
        rows = rows.filter(pk=pk)
    return list(rows.order_by("series_original_start", "pk"))


def _original_start(event: Event) -> datetime:
    """Return a series date's original start, which every series date has.

    Args:
        event: A date of a series.

    Returns:
        The instant the rule produced for this date.

    Raises:
        ValidationError: If the event is not a series date.
    """
    if event.series_original_start is None:
        raise ValidationError({"occurrence": "Choose a date that belongs to this series."})
    return event.series_original_start


def _is_referenced(event: Event) -> bool:
    """Tell whether anything still points at an event, so it cannot be deleted.

    Args:
        event: The Event to check.

    Returns:
        True when it has registrations (any status), discovery links, or LTI line items.
    """
    return (
        event.registrations.exists()
        or event.context_associations.exists()
        or event.lti_line_items.exists()
    )


def _remove_draft(event: Event) -> bool:
    """Delete a date nobody has seen, unless a registration or LTI item points at it.

    Args:
        event: A locked draft or waiting-for-review Event.

    Returns:
        True when the row was deleted.
    """
    if event.registrations.exists() or event.lti_line_items.exists():
        return False
    event.context_associations.all().delete()
    event.delete()
    return True


def _record_series(action: str, series: EventSeries, actor: User, changes: dict[str, Any]) -> None:
    """Write the audit row for a series action.

    Args:
        action: Dotted action slug such as ``event_series.updated``.
        series: The series the action changed.
        actor: Acting user.
        changes: Sanitized change summary.
    """
    record(
        action,
        series,
        actor=actor,
        organization=series.organization,
        changes=changes,
    )


@transaction.atomic
def create_event_series(
    actor: User,
    organization: Organization,
    *,
    rrule: str,
    starts_at: datetime,
    ends_at: datetime,
    title: str,
    event_timezone: str,
    description: str = "",
    category: str = Event.Category.WORKSHOP,
    audience: str | None = None,
    location: str = "",
    capacity: int | None = None,
    waitlist_enabled: bool = False,
    waitlist_mode: str = Event.WaitlistMode.AUTO,
    offer_hours: int = 24,
    cover_id: UUID | None = None,
    online_url: str = "",
    accessibility_notes: str = "",
    free_food: bool = False,
) -> EventSeries:
    """Create a repeating event: a series and its first dates, as drafts.

    Args:
        actor: Acting manager of the organization.
        organization: Hosting organization.
        rrule: Repeat rule in the supported subset.
        starts_at: Start of the first date, with a timezone.
        ends_at: End of the first date.
        title: Shared title.
        event_timezone: IANA zone the wall-clock times are read in.
        description: Shared description.
        category: Shared category.
        audience: Shared audience, or None for the organization default.
        location: Shared location.
        capacity: Shared capacity, or None for no limit.
        waitlist_enabled: Whether a full date takes a waitlist.
        waitlist_mode: ``auto`` or ``offer`` for seats that open.
        offer_hours: Hours to claim an offered seat.
        cover_id: Shared event cover uploaded for this club, or None. Every date takes it.
        online_url: Shared join link, https only, or blank. Every date takes it.
        accessibility_notes: Shared plain-text notes on access.
        free_food: Shared flag for food. Every date takes it.

    Returns:
        The new EventSeries, with its dates created.

    Raises:
        PermissionDenied: If the actor cannot manage the organization.
        ValidationError: If the organization is archived, the rule, times or zone are unusable,
            the cover is not an event cover uploaded for this club, or the join link is not https.
    """
    if organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations cannot create events.")
    if not can_manage_organization(actor, organization):
        raise PermissionDenied("You cannot create events for this organization.")
    zone = _zone_for(event_timezone)
    parsed = _parsed_rule(rrule)
    if ends_at <= starts_at:
        raise ValidationError({"ends_at": "The event must end after it starts."})
    now = timezone.now()
    if starts_at <= now:
        raise ValidationError({"starts_at": "The first date must be in the future."})
    try:
        check_start(parsed, to_local(starts_at, zone))
    except RecurrenceError as exc:
        raise ValidationError({"rrule": str(exc)}) from exc
    cover = _lock_event_cover(organization, cover_id)
    series = EventSeries(
        organization=organization,
        cover=cover,
        created_by=actor,
        rrule=str(parsed),
        timezone=event_timezone,
        dtstart_local=starts_at,
        duration=ends_at - starts_at,
        title=title,
        description=description,
        category=category,
        audience=_audience_for(organization, audience),
        location=location,
        online_url=_clean_online_url(online_url),
        accessibility_notes=accessibility_notes,
        free_food=free_food,
        capacity=capacity,
        waitlist_enabled=waitlist_enabled,
        waitlist_mode=waitlist_mode,
        offer_hours=offer_hours,
    )
    series.full_clean()
    series.save()
    if not _series_instants(series, parsed):
        raise ValidationError({"rrule": "This repeat has no dates. Check the end date."})
    _materialise(series, now)
    _record_series(
        "event_series.created",
        series,
        actor,
        {
            "title": title,
            "rrule": str(parsed),
            "occurrences": Event.objects.filter(series=series).count(),
        },
    )
    return series


@transaction.atomic
def publish_event_series(actor: User, series: EventSeries) -> EventSeries:
    """Publish a series: its upcoming draft dates go live and members hear about it once.

    Later dates are created published. Publishing an already published series changes nothing.

    Args:
        actor: Acting manager of the organization.
        series: The series to publish.

    Returns:
        The published EventSeries.

    Raises:
        PermissionDenied: If the actor cannot manage the organization.
        ValidationError: If the series is cancelled or its organization is archived.
    """
    locked = _lock_series(actor, series.pk, active=False)
    if locked.status == EventSeries.Status.CANCELLED:
        raise ValidationError("Cancelled series cannot be published.")
    if locked.organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations cannot change events.")
    if locked.published_at is not None:
        return locked
    now = timezone.now()
    review = approval_applies(locked.audience, actor)
    locked.published_at = now
    locked.review_new_dates = review
    locked.save(update_fields=["published_at", "review_new_dates", "updated_at"])
    count = Event.objects.filter(
        series=locked, status=Event.Status.DRAFT, starts_at__gt=now
    ).update(
        status=Event.Status.PENDING_REVIEW if review else Event.Status.PUBLISHED,
        calendar_sequence=models.F("calendar_sequence") + 1,
        updated_at=now,
    )
    if count and not review:
        first = (
            Event.objects.select_related("organization")
            .filter(series=locked, status=Event.Status.PUBLISHED, starts_at__gt=now)
            .order_by("starts_at", "pk")
            .first()
        )
        if first is not None:
            _enqueue_new_event_fanout(actor, first)
    _record_series(
        "event_series.published",
        locked,
        actor,
        {"title": locked.title, "occurrences": count, "review": review},
    )
    return locked


def extend_event_series(*, now: datetime | None = None) -> int:
    """Create the dates that series need next, for the worker to run on every pass.

    Only series whose horizon ends within ``SERIES_HORIZON_LEAD`` are touched, so a pass usually
    does one indexed lookup and nothing else. Each series is extended in its own transaction. A
    series that fails is logged and skipped, so the others still get their dates.

    Args:
        now: Reference time. Defaults to the current time.

    Returns:
        Number of occurrence rows created.
    """
    current = now or timezone.now()
    due = list(
        EventSeries.objects.filter(
            status=EventSeries.Status.ACTIVE,
            organization__status=Organization.Status.ACTIVE,
            generated_until__isnull=False,
            generated_until__lt=current + SERIES_HORIZON_LEAD,
        )
        .order_by("generated_until", "pk")
        .values_list("pk", flat=True)[:SERIES_EXTEND_BATCH]
    )
    created = 0
    for series_pk in due:
        try:
            created += _extend_one(series_pk, current)
        except Exception as exc:
            _log_item_failure("extend_event_series", series_pk, exc)
    return created


@transaction.atomic
def _extend_one(series_pk: UUID, now: datetime) -> int:
    """Recheck one series under its lock, then create its missing dates.

    Args:
        series_pk: Primary key of the series.
        now: Reference time.

    Returns:
        Number of occurrence rows created.
    """
    series = (
        EventSeries.objects.select_for_update(of=("self",))
        .select_related("organization")
        .get(pk=series_pk)
    )
    if (
        series.status != EventSeries.Status.ACTIVE
        or series.organization.status != Organization.Status.ACTIVE
        or series.generated_until is None
        or series.generated_until >= now + SERIES_HORIZON_LEAD
    ):
        return 0
    return _materialise(series, now)


@transaction.atomic
def update_event_series_occurrence(
    actor: User, series: EventSeries, occurrence_id: UUID | None, **changes: Any
) -> Event:
    """Change one date only ("this event"), which detaches it from the series.

    Args:
        actor: Acting manager of the organization.
        series: The series the date belongs to.
        occurrence_id: Primary key of the date.
        **changes: Event fields to change, as ``update_event`` accepts them.

    Returns:
        The updated, detached Event.

    Raises:
        PermissionDenied: If the actor cannot manage the organization.
        ValidationError: If the date is not in the series or the change is refused.
    """
    locked = _lock_series(actor, series.pk, active=True)
    occurrence = _series_occurrence(locked, occurrence_id)
    updated = update_event(actor, occurrence, **changes)
    Event.objects.filter(pk=updated.pk).update(series_detached=True)
    updated.series_detached = True
    _record_series(
        "event_series.updated",
        locked,
        actor,
        {"scope": SERIES_SCOPE_THIS, "occurrence": str(updated.pk), "fields": sorted(changes)},
    )
    return updated


@transaction.atomic
def update_event_series_template(actor: User, series: EventSeries, **changes: Any) -> EventSeries:
    """Change the shared details of every upcoming, non-detached date ("all events").

    Dates that have started, cancelled dates and detached dates are not changed. Opening a
    published members-only series to campus under approval makes its later dates wait for review.

    Args:
        actor: Acting manager of the organization.
        series: The series to change.
        **changes: Shared fields, from ``SERIES_TEMPLATE_FIELDS``.

    Returns:
        The updated series.

    Raises:
        PermissionDenied: If the actor cannot manage the organization.
        ValidationError: If a field is not shared, a value is invalid, or a date refuses it.
    """
    unknown = sorted(set(changes) - SERIES_TEMPLATE_FIELDS)
    if unknown:
        raise ValidationError(
            {name: "Only the shared details change for all events." for name in unknown}
        )
    # The manager check comes first, so a non-manager is refused with 403 whatever the link says.
    locked = _lock_series(actor, series.pk, active=True)
    old_online_url = locked.online_url
    if "online_url" in changes:
        # The series row is saved directly, and with no upcoming dates nothing else checks the link.
        changes["online_url"] = _clean_online_url(changes["online_url"])
    cover_given = "cover_id" in changes
    cover_id: UUID | None = changes.pop("cover_id", None)
    date_changes: dict[str, Any] = dict(changes)
    if cover_given:
        date_changes["cover_id"] = cover_id
    dates = Event.objects.filter(
        series=locked, series_detached=False, starts_at__gt=timezone.now()
    ).exclude(status=Event.Status.CANCELLED)
    if date_changes:
        # The dates are locked before any club image, the order update_event uses for one date.
        _lock_dates(dates)
    # The cover is checked here, before any date is changed, so a bad id changes nothing.
    replaced_cover_id: UUID | None = None
    if cover_given and cover_id != locked.cover_id:
        new_cover = _lock_event_cover(locked.organization, cover_id)
        replaced_cover_id = locked.cover_id
        locked.cover = new_cover
    widening = (
        locked.published_at is not None
        and locked.audience == Event.Audience.MEMBER
        and changes.get("audience") == Event.Audience.CAMPUS
        and approval_applies(Event.Audience.CAMPUS, actor)
    )
    for field, value in changes.items():
        setattr(locked, field, value)
    if widening:
        # Dates created later wait for review, as the dates published under approval did.
        locked.review_new_dates = True
    locked.full_clean()
    locked.save()
    updated = 0
    if date_changes:
        for row in dates.order_by("starts_at", "pk"):
            update_event(actor, row, **date_changes)
            updated += 1
    # Once every date has moved, the old series image stays in use only if a date still has it.
    _orphan_if_unused(replaced_cover_id)
    if locked.online_url != old_online_url:
        # Each date that moved has its own row from update_event. This one records the shared
        # link on the series itself, which still changes when no upcoming date is left.
        record(
            "event.online_link_changed",
            locked,
            actor=actor,
            organization=locked.organization,
            changes={
                "title": locked.title,
                "online_url": [old_online_url, locked.online_url],
            },
        )
    if cover_given:
        changes["cover_id"] = cover_id
    _record_series(
        "event_series.updated",
        locked,
        actor,
        {"scope": SERIES_SCOPE_ALL, "fields": sorted(changes), "occurrences": updated},
    )
    return locked


@transaction.atomic
def split_event_series(
    actor: User,
    series: EventSeries,
    occurrence_id: UUID | None,
    *,
    rrule: str | None = None,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    event_timezone: str | None = None,
) -> EventSeries:
    """Change this date and every date after it by starting a new series from this date.

    The old series keeps the dates before this one. The new series starts at this date's new time
    and takes the dates of the new rule in order. The pivot takes the first new date. Each later
    date takes the new date in the same place of the old rule, so a date removed from the pattern
    leaves its place empty instead of pulling the dates after it onto earlier days. Cancelled dates
    keep their status and their place, so they are never created again as live dates. The date the
    change starts from rejoins the new series, even if it was edited on its own before. Later dates
    that were edited on their own keep their own time and stay detached. A later date with no place
    left stays in the old series, detached, when it has registrations, and is
    deleted otherwise, and people who marked a published one Interested are told it was
    cancelled. Cancelled dates with no place are left as they are. New dates that no old date
    fills are created as drafts or published.

    Args:
        actor: Acting manager of the organization.
        series: The series the date belongs to.
        occurrence_id: Primary key of the date the change starts from. It must not have started.
        rrule: Replacement repeat rule for the new series, or None to keep the pattern.
        starts_at: New start for this date and the new series, or None to keep it.
        ends_at: New end for this date, or None to keep it.
        event_timezone: New zone for this date and the new series, or None to keep it.

    Returns:
        The new EventSeries.

    Raises:
        PermissionDenied: If the actor cannot manage the organization.
        ValidationError: If the date has started or is cancelled, is not part of the series rule,
            the organization is archived, or the new rule has no dates.
    """
    locked = _lock_series(actor, series.pk, active=True)
    if locked.organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations cannot change events.")
    occurrence = _series_occurrence(locked, occurrence_id)
    now = timezone.now()
    if occurrence.status == Event.Status.CANCELLED:
        raise ValidationError("Cancelled events are immutable.")
    if occurrence.starts_at <= now:
        raise ValidationError({"occurrence": "Choose a date that has not started yet."})
    old_zone = ZoneInfo(locked.timezone)
    old_rule = _parsed_rule(locked.rrule)
    old_instants = _series_instants(locked, old_rule)
    pivot = _original_start(occurrence)
    place = {instant: index for index, instant in enumerate(old_instants)}
    pivot_place = place.get(pivot)
    if pivot_place is None:
        raise ValidationError({"occurrence": "Choose a date that belongs to this series."})
    _lock_dates(Event.objects.filter(series=locked, series_original_start__gte=pivot))

    schedule: dict[str, Any] = {}
    if starts_at is not None:
        schedule["starts_at"] = starts_at
    if ends_at is not None:
        schedule["ends_at"] = ends_at
    if event_timezone is not None:
        schedule["timezone"] = event_timezone
    if schedule:
        occurrence = update_event(actor, occurrence, **schedule)

    new_zone_name = event_timezone or locked.timezone
    new_zone = _zone_for(new_zone_name)
    new_start = occurrence.starts_at
    new_duration = occurrence.ends_at - occurrence.starts_at
    if rrule is not None:
        new_rule = _parsed_rule(rrule)
    elif old_rule.count is not None:
        remaining = [instant for instant in old_instants if instant >= pivot]
        if not remaining:
            raise ValidationError(
                {"occurrence": "No dates follow this one. Change this event instead."}
            )
        new_rule = replace(old_rule, count=len(remaining))
    else:
        new_rule = old_rule
    try:
        check_start(new_rule, to_local(new_start, new_zone))
    except RecurrenceError as exc:
        raise ValidationError({"rrule": str(exc)}) from exc

    new_series = EventSeries(
        organization=locked.organization,
        cover_id=locked.cover_id,
        created_by=actor,
        rrule=str(new_rule),
        timezone=new_zone_name,
        dtstart_local=new_start,
        duration=new_duration,
        title=locked.title,
        description=locked.description,
        category=locked.category,
        audience=locked.audience,
        location=locked.location,
        online_url=locked.online_url,
        accessibility_notes=locked.accessibility_notes,
        free_food=locked.free_food,
        capacity=locked.capacity,
        waitlist_enabled=locked.waitlist_enabled,
        waitlist_mode=locked.waitlist_mode,
        offer_hours=locked.offer_hours,
        published_at=locked.published_at,
        review_new_dates=locked.review_new_dates,
    )
    new_series.save()
    new_instants = _series_instants(new_series, new_rule)
    if not new_instants:
        raise ValidationError({"rrule": "This repeat has no dates from this one onwards."})

    locked.rrule = str(
        replace(old_rule, count=None, until=to_local(pivot, old_zone) - timedelta(seconds=1))
    )
    locked.generated_until = None
    locked.save(update_fields=["rrule", "generated_until", "updated_at"])

    for row in _series_rows(locked, from_original=pivot, include_cancelled=True):
        offset = place.get(_original_start(row), -1) - pivot_place
        if not 0 <= offset < len(new_instants):
            if row.status == Event.Status.CANCELLED:
                continue
            if _is_referenced(row):
                Event.objects.filter(pk=row.pk).update(series_detached=True)
            else:
                # The delete takes the Interested marks with it, so those people are told first.
                if row.status == Event.Status.PUBLISHED:
                    _notify_interested(row, cancelled=True, already_told=())
                row.delete()
            continue
        target = new_instants[offset]
        target_end = target + new_duration
        # The pivot starts the new series, so it is attached even if it was edited on its own. Other
        # detached dates keep the time they were given. Cancelled dates only hold their place, and
        # update_event refuses them, so they skip the reschedule too.
        is_pivot = row.pk == occurrence.pk
        keeps_own_time = row.series_detached and not is_pivot
        if (
            row.status != Event.Status.CANCELLED
            and not keeps_own_time
            and (
                row.starts_at != target
                or row.ends_at != target_end
                or row.timezone != new_zone_name
            )
        ):
            update_event(actor, row, starts_at=target, ends_at=target_end, timezone=new_zone_name)
        fields: dict[str, Any] = {"series": new_series, "series_original_start": target}
        if is_pivot:
            fields["series_detached"] = False
        Event.objects.filter(pk=row.pk).update(**fields)

    _materialise(new_series, now)
    _record_series(
        "event_series.updated",
        locked,
        actor,
        {
            "scope": SERIES_SCOPE_FOLLOWING,
            "occurrence": str(occurrence.pk),
            "new_series": str(new_series.pk),
            "rrule": str(new_rule),
        },
    )
    return new_series


@transaction.atomic
def cancel_event_series(
    actor: User,
    series: EventSeries,
    *,
    scope: str,
    occurrence_id: UUID | None = None,
) -> EventSeries:
    """Cancel one date, this date and later ones, or the whole series.

    Published dates are cancelled through ``cancel_event``, so registrants are notified. Draft and
    waiting dates have no audience yet, so they are deleted. Dates that have started are never
    touched: "this and following" refuses a date that has started, and "all" cancels only dates
    that have not started.

    Args:
        actor: Acting manager of the organization.
        series: The series to cancel from.
        scope: ``this``, ``following`` or ``all``.
        occurrence_id: Primary key of the date for ``this`` and ``following``.

    Returns:
        The series after the cancel.

    Raises:
        PermissionDenied: If the actor cannot manage the organization.
        ValidationError: If the scope is unknown, the date is missing or not in the series, or
            the scope is "following" and the date has started.
    """
    if scope not in SERIES_SCOPES:
        raise ValidationError({"scope": "Choose this event, this and following, or all events."})
    locked = _lock_series(actor, series.pk, active=False)
    now = timezone.now()
    if scope == SERIES_SCOPE_ALL:
        if locked.status == EventSeries.Status.CANCELLED:
            return locked
        rows = _series_rows(locked, starts_after=now)
        locked.status = EventSeries.Status.CANCELLED
        locked.generated_until = None
        locked.save(update_fields=["status", "generated_until", "updated_at"])
    else:
        occurrence = _series_occurrence(locked, occurrence_id)
        if scope == SERIES_SCOPE_THIS:
            rows = _series_rows(locked, pk=occurrence.pk)
        else:
            if occurrence.starts_at <= now:
                raise ValidationError({"occurrence": "Choose a date that has not started yet."})
            pivot = _original_start(occurrence)
            old_zone = ZoneInfo(locked.timezone)
            old_rule = _parsed_rule(locked.rrule)
            locked.rrule = str(
                replace(
                    old_rule, count=None, until=to_local(pivot, old_zone) - timedelta(seconds=1)
                )
            )
            locked.generated_until = None
            locked.save(update_fields=["rrule", "generated_until", "updated_at"])
            rows = _series_rows(locked, from_original=pivot, starts_after=now)

    cancelled = 0
    removed = 0
    for row in rows:
        if row.status in (Event.Status.DRAFT, Event.Status.PENDING_REVIEW):
            if _remove_draft(row):
                removed += 1
        else:
            cancel_event(actor, row)
            cancelled += 1
    _record_series(
        "event_series.cancelled",
        locked,
        actor,
        {
            "scope": scope,
            "occurrence": str(occurrence_id) if occurrence_id else "",
            "cancelled": cancelled,
            "removed": removed,
        },
    )
    return locked
