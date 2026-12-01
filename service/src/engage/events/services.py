"""Services for campus events, attendance management, check-in, and LTI discovery."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.db.models import Count, Exists, OuterRef, Q, QuerySet, Subquery, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.services import lock_user_for_write
from engage.audit.services import record
from engage.lti.ags import enqueue_attendance_score_sync
from engage.lti.models import AgsScoreJob, LaunchGrant, LTIContext
from engage.lti.services import has_elevated_role, launch_grant_is_valid_for_context
from engage.notifications.models import NotificationKind
from engage.notifications.services import notify_many
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    _is_staff,
    can_manage_organization,
    organization_is_visible_to,
)

from .models import (
    Attendance,
    CalendarFeedToken,
    CheckInAttempt,
    ContextEvent,
    Event,
    Registration,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser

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

# Changes attendees need to act on. Only these notify registrants. Other calendar fields do not.
SCHEDULE_OR_PLACE_FIELDS = frozenset({"starts_at", "ends_at", "timezone", "location"})


# Frontend keypad length mirrors this in frontend/src/lib/checkin.ts; change both together.
CHECKIN_PIN_LENGTH = 6


def _new_checkin_pin() -> str:
    """Generate a random check-in PIN of CHECKIN_PIN_LENGTH digits.

    Returns:
        Zero-padded PIN string.
    """
    return f"{secrets.randbelow(10**CHECKIN_PIN_LENGTH):0{CHECKIN_PIN_LENGTH}d}"


def _notify_new_event(actor: User, event: Event) -> None:
    """Tell the active members of the hosting club that an event was published.

    The actor is left out, because the person who published the event already knows.

    Args:
        actor: User who published the event.
        event: The newly published Event, with its organization loaded.
    """
    members = (
        User.objects.filter(
            is_active=True,
            organization_memberships__organization=event.organization,
            organization_memberships__state=Membership.State.ACTIVE,
        )
        .exclude(pk=actor.pk)
        .distinct()
    )
    notify_many(
        members,
        NotificationKind.NEW_EVENT,
        title=f"New event from {event.organization.name}: {event.title}",
        body=f"{event.title} ({event.starts_at.isoformat()}).",
        url=f"/events/{event.pk}",
        organization=event.organization,
        event=event,
        email_subject=f"{event.organization.name}: new event",
        email_body=f"{event.title} ({event.starts_at.isoformat()}).",
    )


def _notify_event_updated(event: Event) -> None:
    """Tell active registrants that the time or place of a published event changed.

    Args:
        event: The published Event after the change, with its organization loaded.
    """
    users = [
        registration.user
        for registration in Registration.objects.select_related("user").filter(
            event=event, status=Registration.Status.REGISTERED
        )
    ]
    notify_many(
        users,
        NotificationKind.EVENT_UPDATED,
        title=f"Time or place changed: {event.title}",
        body=f"{event.title} has a new time or place. Check the event page for details.",
        url=f"/events/{event.pk}",
        organization=event.organization,
        event=event,
        email_subject=f"{event.title}: time or place changed",
        email_body=f"{event.title} ({event.starts_at.isoformat()}) — time or place changed.",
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


def with_active_registration_count(queryset: QuerySet[Event]) -> QuerySet[Event]:
    """Annotate events with their active registration count.

    A correlated subquery keeps the count exact when the caller joins memberships or
    associations, which would otherwise multiply registration rows.

    Args:
        queryset: Event queryset to annotate.

    Returns:
        Queryset whose events carry an ``active_reg_count`` integer.
    """
    active = (
        Registration.objects.filter(event=OuterRef("pk"), status=Registration.Status.REGISTERED)
        .order_by()
        .values("event")
        .annotate(total=Count("pk"))
        .values("total")
    )
    return queryset.annotate(active_reg_count=Coalesce(Subquery(active), 0))


def with_viewer_state(
    queryset: QuerySet[Event], user: User | AnonymousUser | object
) -> QuerySet[Event]:
    """Annotate events with the viewer's own registration status and officer role.

    Args:
        queryset: Event queryset to annotate.
        user: Viewing user.

    Returns:
        Queryset whose events carry ``viewer_registration_status`` and ``viewer_is_officer``.
    """
    if not getattr(user, "is_authenticated", False) or not isinstance(user, User):
        return queryset.annotate(
            viewer_registration_status=models.Value(None, output_field=models.CharField(null=True)),
            viewer_is_officer=models.Value(False, output_field=models.BooleanField()),
        )
    own_status = Registration.objects.filter(event=OuterRef("pk"), user=user).values("status")[:1]
    officer = Membership.objects.filter(
        organization=OuterRef("organization"),
        user=user,
        state=Membership.State.ACTIVE,
        role=Membership.Role.OFFICER,
    )
    return queryset.annotate(
        viewer_registration_status=Subquery(own_status),
        viewer_is_officer=Exists(officer),
    )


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
    if not organization_is_visible_to(user, event.organization):
        return False
    if event.status != Event.Status.PUBLISHED:
        if not getattr(user, "is_authenticated", False):
            return False
        if _is_staff(user) or can_manage_organization(user, event.organization):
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


def _require_event_manager(actor: User, event: Event) -> None:
    """Ensure acting user has authority to manage an event.

    Args:
        actor: Acting user.
        event: Target Event.

    Raises:
        PermissionDenied: If user cannot manage the event's organization.
    """
    if not can_manage_organization(actor, event.organization):
        raise PermissionDenied("You cannot manage this event.")


def _check_capacity(event: Event) -> None:
    """Validate that event capacity is not lower than active registrations.

    Args:
        event: Target Event to check.

    Raises:
        ValidationError: If capacity is below currently registered count.
    """
    if event.capacity is not None and _active_registration_count(event) > event.capacity:
        raise ValidationError("Capacity cannot be below active registrations.")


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

    Returns:
        Created Event model instance.

    Raises:
        ValidationError: If organization is archived or initial status is not draft.
        PermissionDenied: If actor cannot manage the organization.
    """
    if organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations cannot create events.")
    if not can_manage_organization(actor, organization):
        raise PermissionDenied("You cannot create events for this organization.")
    if audience is None:
        audience = (
            Event.Audience.MEMBER
            if organization.kind == Organization.Kind.COURSE_SPACE
            else Event.Audience.CAMPUS
        )
    if status != Event.Status.DRAFT:
        raise ValidationError("New events must start as drafts.")
    event = Event(
        organization=organization,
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
        capacity=capacity,
        checkin_pin=_new_checkin_pin(),
    )
    event.full_clean()
    event.save()
    return event


def _transition_status(locked: Event, actor: User, requested: str) -> None:
    """Transition event lifecycle status enforcing draft -> published -> cancelled.

    Args:
        locked: Locked Event instance.
        actor: Acting user.
        requested: Requested target status.

    Raises:
        ValidationError: If transition violates lifecycle sequence.
    """
    if requested == locked.status:
        return
    if locked.status == Event.Status.DRAFT and requested == Event.Status.PUBLISHED:
        locked.status = requested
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
        **changes: Keyword arguments of fields to update.

    Returns:
        Updated Event model instance.

    Raises:
        PermissionDenied: If actor lacks management rights.
        ValidationError: If event is cancelled, organization is archived, or capacity negative.
    """
    locked = Event.objects.select_for_update().select_related("organization").get(pk=event.pk)
    if not can_manage_organization(actor, locked.organization):
        raise PermissionDenied("You cannot edit this event.")
    if locked.status == Event.Status.CANCELLED:
        raise ValidationError("Cancelled events are immutable.")

    old_status = locked.status
    requested_status = changes.pop("status", locked.status)
    if (
        locked.organization.status != Organization.Status.ACTIVE
        and requested_status != Event.Status.CANCELLED
    ):
        raise ValidationError("Archived organizations cannot change events.")
    _transition_status(locked, actor, str(requested_status))
    if requested_status == Event.Status.CANCELLED:
        _cancel_active_registrations(actor, locked)
    calendar_changed = requested_status != old_status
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
    locked.full_clean()
    if locked.capacity is not None:
        _check_capacity(locked)
    if calendar_changed and requested_status != Event.Status.CANCELLED:
        locked.calendar_sequence += 1
    locked.save()
    if old_status == Event.Status.DRAFT and locked.status == Event.Status.PUBLISHED:
        _notify_new_event(actor, locked)
    elif (
        schedule_or_place_changed
        and old_status == Event.Status.PUBLISHED
        and locked.status == Event.Status.PUBLISHED
    ):
        _notify_event_updated(locked)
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
    """Replace the self-check-in PIN of an event with a fresh random one.

    Args:
        actor: Acting manager user.
        event: Target Event.

    Returns:
        Event instance carrying the new PIN.

    Raises:
        PermissionDenied: If actor cannot manage the event organization.
        ValidationError: If the event is cancelled.
    """
    locked = Event.objects.select_for_update().select_related("organization").get(pk=event.pk)
    _require_event_manager(actor, locked)
    if locked.status == Event.Status.CANCELLED:
        raise ValidationError("Cancelled events are immutable.")
    locked.checkin_pin = _new_checkin_pin()
    locked.save(update_fields=["checkin_pin", "updated_at"])
    record(
        "event.pin_rotated",
        locked,
        actor=actor,
        organization=locked.organization,
        changes={"title": locked.title, "rotated": True},
    )
    return locked


def _cancel_active_registrations(actor: User, event: Event) -> None:
    """Cancel every active registration of an event being cancelled and notify attendees.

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
        .filter(event=event, status=Registration.Status.REGISTERED)
    )
    users: list[User] = []
    for registration in registrations:
        registration.status = Registration.Status.CANCELLED
        registration.cancelled_by = actor
        registration.cancelled_at = now
        registration.save()
        users.append(registration.user)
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


@transaction.atomic
def register_for_event(event: Event, user: User) -> Registration:
    """Register a user for an event.

    Args:
        event: Target Event to register for.
        user: Active User attending the event.

    Returns:
        Active Registration model instance.

    Raises:
        PermissionDenied: If user is inactive or erased, or cannot view the event.
        ValidationError: If the event is not published or its capacity is exhausted.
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
    if registration and registration.status == Registration.Status.REGISTERED:
        return registration
    if locked_event.status != Event.Status.PUBLISHED:
        raise ValidationError("This event is not open for registration.")
    if (
        locked_event.capacity is not None
        and _active_registration_count(locked_event) >= locked_event.capacity
    ):
        raise ValidationError("This event is full.")

    if registration is None:
        registration = Registration(event=locked_event, user=user)
    registration.status = Registration.Status.REGISTERED
    registration.cancelled_by = None
    registration.cancelled_at = None
    registration.registered_at = timezone.now()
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


@transaction.atomic
def cancel_registration(actor: User, registration: Registration) -> Registration:
    """Cancel an active registration.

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
    if locked.user_id != getattr(actor, "pk", None) and not can_manage_organization(
        actor, event.organization
    ):
        raise PermissionDenied("You cannot cancel this registration.")
    if event.status == Event.Status.CANCELLED:
        raise ValidationError("Cancelled events cannot change registrations.")
    locked.status = Registration.Status.CANCELLED
    locked.cancelled_by = actor
    locked.cancelled_at = timezone.now()
    locked.save()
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
    return locked


@transaction.atomic
def check_in_registration(
    actor: User,
    registration: Registration,
    *,
    checked_in_at: datetime | None = None,
) -> Attendance:
    """Mark an attendee as checked in by an event manager.

    Args:
        actor: Event manager performing check-in.
        registration: Active Registration model instance.
        checked_in_at: Optional check-in timestamp.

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
    if locked.status != Registration.Status.REGISTERED:
        raise ValidationError("Only active registrations can check in.")
    attendance, _ = Attendance.objects.select_for_update(of=("self",)).get_or_create(
        registration=locked
    )
    if attendance.is_voided:
        raise ValidationError("Voided attendance must be restored explicitly.")
    now = timezone.now()
    attendance.checked_in_at = checked_in_at or now
    attendance.checked_in_by = actor
    attendance.save()
    enqueue_attendance_score_sync(
        locked_event,
        locked.user_id,
        target_state=AgsScoreJob.TargetState.PRESENT,
        now=now,
    )
    return attendance


CHECKIN_REFUSED = "Invalid check-in PIN."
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
        expected: Stored event PIN.
        value: Raw submitted PIN.

    Returns:
        True only when both values are non-empty and equal.
    """
    given = _normalise_pin(value)
    return bool(expected and given) and secrets.compare_digest(expected.encode(), given.encode())


def _attempt_self_check_in(user: User, event: Event, pin: object) -> Attendance | None:
    """Attempt a PIN self-check-in under row locks, returning None when refused.

    Failed PINs are counted per attendee and event and persisted by the caller before the
    refusal is raised, so repeated guesses cannot roll their own counter back. A per-event
    cap across all attendees stops many accounts from jointly guessing the PIN.

    Args:
        user: Authenticated attendee User.
        event: Target Event.
        pin: Submitted PIN.

    Returns:
        Attendance record on success, or None for any refusal the caller must report generically.

    Raises:
        ValidationError: If the check-in window is closed (only after authorization).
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
    if not _pin_matches(locked.checkin_pin, pin):
        if not in_failure_window:
            attempt.window_start = now
            attempt.failed_count = 0
        attempt.failed_count += 1
        attempt.save(update_fields=["failed_count", "window_start"])
        return None

    if not is_registered:
        registration = register_for_event(locked, user)
    attendance, _ = Attendance.objects.select_for_update(of=("self",)).get_or_create(
        registration=registration
    )
    if attendance.is_voided:
        raise ValidationError("Voided attendance must be restored explicitly.")
    if not attendance.checked_in_at:
        attendance.checked_in_at = now
    attendance.checked_in_by = user
    attendance.save()
    enqueue_attendance_score_sync(
        locked,
        user.pk,
        target_state=AgsScoreJob.TargetState.PRESENT,
        now=now,
    )
    return attendance


def self_check_in(user: User, event: Event, pin: object) -> Attendance:
    """Allow an attendee to self-check-in using the event PIN code.

    Authorization runs before the PIN is compared, and every refusal raises the same
    generic error, so responses do not reveal whether the PIN or the access rule failed.

    Args:
        user: Authenticated attendee User.
        event: Target Event.
        pin: Submitted PIN (string or JSON number).

    Returns:
        Attendance record with check-in timestamp.

    Raises:
        PermissionDenied: If user is unauthenticated, inactive, or erased.
        ValidationError: If the check-in is refused or the window is closed.
    """
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", True):
        raise PermissionDenied("Authentication required to check in.")
    with transaction.atomic():
        # Self check-in can create a seat through register_for_event, and it locks the event
        # before that call. Taking the user row first keeps the User, Event order for it too.
        lock_user_for_write(user, "Authentication required to check in.")
        attendance = _attempt_self_check_in(user, event, pin)
    if attendance is None:
        raise ValidationError(CHECKIN_REFUSED)
    return attendance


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


def visible_events_for(user: User | AnonymousUser | object) -> QuerySet[Event]:
    """Return events the user may see.

    Published events follow audience and organization visibility. Cancelled events remain
    visible to anyone registered for them. Drafts and cancelled events are visible to officers
    of the hosting organization, and staff see every event of an active organization. Course
    associations are discovery hints and never widen visibility.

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
    officer_orgs = Membership.objects.filter(
        user=user_obj, state=Membership.State.ACTIVE, role=Membership.Role.OFFICER
    ).values("organization")
    organization_visible = Q(organization__visibility=Organization.Visibility.LISTED) | Q(
        organization__in=member_orgs
    )
    audience_visible = Q(audience=Event.Audience.CAMPUS) | Q(
        audience=Event.Audience.MEMBER, organization__in=member_orgs
    )
    registered = Q(pk__in=Registration.objects.filter(user=user_obj).values("event"))
    published = Q(status=Event.Status.PUBLISHED) | (Q(status=Event.Status.CANCELLED) & registered)
    return queryset.filter(
        (published & audience_visible & organization_visible)
        | Q(
            status__in=[Event.Status.DRAFT, Event.Status.CANCELLED],
            organization__in=officer_orgs,
        )
    )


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
    if not can_view_event(actor, locked):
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
        token.save(update_fields=["revoked_at"])

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    feed_token = CalendarFeedToken.objects.create(user=user, token_hash=token_hash)
    return raw_token, feed_token
