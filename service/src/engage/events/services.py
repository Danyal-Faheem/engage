from __future__ import annotations

import secrets
from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from engage.lti.services import has_elevated_role, launch_grant_is_valid_for_context
from engage.notifications import queue_email
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    _is_staff,
    can_manage_organization,
    organization_is_visible_to,
)

from .models import Attendance, ContextEvent, Event, Registration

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
    "checkin_pin",
}


def _notify_event(recipient: str | None, event: Event, message: str) -> None:
    queue_email(
        recipient=recipient,
        subject=f"{event.title}: {message}",
        body=f"{event.title} ({event.starts_at.isoformat()}) — {message}.",
    )


def _active_registration_count(event: Event) -> int:
    return Registration.objects.filter(
        event=event,
        status=Registration.Status.REGISTERED,
    ).count()


def can_view_event(user: object, event: Event) -> bool:
    if not getattr(user, "is_authenticated", False):
        return False
    if event.status != Event.Status.PUBLISHED:
        return False
    if event.organization.status != Organization.Status.ACTIVE:
        return False
    if not organization_is_visible_to(user, event.organization):
        return False
    if _is_staff(user) or event.audience == Event.Audience.CAMPUS:
        return True
    return Membership.objects.filter(
        organization=event.organization,
        user=user,
        state=Membership.State.ACTIVE,
    ).exists()


def _require_event_manager(actor: object, event: Event) -> None:
    if not can_manage_organization(actor, event.organization):
        raise PermissionDenied("You cannot manage this event.")


def _check_capacity(event: Event) -> None:
    if event.capacity is not None and _active_registration_count(event) > event.capacity:
        raise ValidationError("Capacity cannot be below active registrations.")


@transaction.atomic
def create_event(
    actor: object,
    organization: Organization,
    *,
    title: str,
    starts_at: datetime,
    ends_at: datetime,
    description: str = "",
    category: str = Event.Category.WORKSHOP,
    status: str = Event.Status.DRAFT,
    audience: str = Event.Audience.CAMPUS,
    event_timezone: str = "UTC",
    location: str = "",
    capacity: int | None = None,
    checkin_pin: str = "",
    timezone: str | None = None,
) -> Event:
    if organization.status != Organization.Status.ACTIVE:
        raise ValidationError("Archived organizations cannot create events.")
    if not can_manage_organization(actor, organization):
        raise PermissionDenied("You cannot create events for this organization.")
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
        checkin_pin=checkin_pin,
    )
    event.full_clean()
    event.save()
    return event


def _transition_status(locked: Event, actor: object, requested: str) -> None:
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
def update_event(actor: object, event: Event, **changes: object) -> Event:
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
    calendar_changed = requested_status != old_status
    for field, value in changes.items():
        if field in CALENDAR_FIELDS - {"status"}:
            old_value = getattr(locked, field)
            if field == "capacity":
                if value is not None and int(value) < 0:
                    raise ValidationError("Capacity cannot be negative.")
                locked.capacity = value
            else:
                setattr(locked, field, value)
            calendar_changed = calendar_changed or old_value != value
    locked.full_clean()
    if locked.capacity is not None:
        _check_capacity(locked)
    if calendar_changed and requested_status != Event.Status.CANCELLED:
        locked.calendar_sequence += 1
    locked.save()
    if requested_status == Event.Status.PUBLISHED and old_status != Event.Status.PUBLISHED:
        _notify_event(None, locked, "published")
    return locked


@transaction.atomic
def publish_event(actor: object, event: Event) -> Event:
    return update_event(actor, event, status=Event.Status.PUBLISHED)


@transaction.atomic
def cancel_event(actor: object, event: Event) -> Event:
    locked = Event.objects.select_for_update().get(pk=event.pk)
    if locked.status == Event.Status.CANCELLED:
        return locked
    return update_event(actor, locked, status=Event.Status.CANCELLED)


@transaction.atomic
def set_event_capacity(actor: object, event: Event, capacity: int | None) -> Event:
    if capacity is not None and capacity < 0:
        raise ValidationError("Capacity cannot be negative.")
    return update_event(actor, event, capacity=capacity)


def _registration_recipient(registration: Registration) -> str | None:
    return registration.user.email


@transaction.atomic
def register_for_event(event: Event, user: object) -> Registration:
    if not getattr(user, "is_active", True):
        raise PermissionDenied("Inactive users cannot register for events.")
    locked_event = Event.objects.select_for_update().select_related("organization").get(pk=event.pk)
    if not can_view_event(user, locked_event):
        raise PermissionDenied("You cannot register for this event.")
    registration = (
        Registration.objects.select_for_update()
        .select_related("user", "event")
        .filter(event=locked_event, user=user)
        .first()
    )
    if registration and registration.status == Registration.Status.REGISTERED:
        return registration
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
    _notify_event(_registration_recipient(registration), locked_event, "registration confirmed")
    return registration


@transaction.atomic
def cancel_registration(actor: object, registration: Registration) -> Registration:
    event = Event.objects.select_for_update().get(pk=registration.event_id)
    locked = (
        Registration.objects.select_for_update()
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
    _notify_event(_registration_recipient(locked), event, "registration cancelled")
    return locked


@transaction.atomic
def check_in_registration(
    actor: object,
    registration: Registration,
    *,
    checked_in_at: datetime | None = None,
) -> Attendance:
    locked = (
        Registration.objects.select_for_update()
        .select_related("event__organization")
        .get(pk=registration.pk)
    )
    _require_event_manager(actor, locked.event)
    if locked.status != Registration.Status.REGISTERED:
        raise ValidationError("Only active registrations can check in.")
    attendance, _ = Attendance.objects.select_for_update().get_or_create(registration=locked)
    if attendance.is_voided:
        raise ValidationError("Voided attendance must be restored explicitly.")
    attendance.checked_in_at = checked_in_at or timezone.now()
    attendance.checked_in_by = actor
    attendance.save()
    return attendance


@transaction.atomic
def self_check_in(user: object, event: Event, pin: str) -> Attendance:
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", True):
        raise PermissionDenied("Authentication required to check in.")
    current_event = Event.objects.select_related("organization").get(pk=event.pk)
    if current_event.status != Event.Status.PUBLISHED:
        raise ValidationError("Only published events allow check-in.")
    if not current_event.checkin_pin or not secrets.compare_digest(
        current_event.checkin_pin.strip(), pin.strip()
    ):
        raise ValidationError("Invalid check-in PIN.")

    registration = (
        Registration.objects.select_for_update().filter(event=current_event, user=user).first()
    )
    if registration is None:
        registration = register_for_event(current_event, user)
    elif registration.status != Registration.Status.REGISTERED:
        registration = register_for_event(current_event, user)

    attendance, _ = Attendance.objects.select_for_update().get_or_create(registration=registration)
    if attendance.is_voided:
        raise ValidationError("Voided attendance must be restored explicitly.")
    if not attendance.checked_in_at:
        attendance.checked_in_at = timezone.now()
    attendance.checked_in_by = user
    attendance.save()
    return attendance


@transaction.atomic
def void_attendance(actor: object, attendance: Attendance) -> Attendance:
    locked = (
        Attendance.objects.select_for_update()
        .select_related("registration__event__organization")
        .get(pk=attendance.pk)
    )
    _require_event_manager(actor, locked.registration.event)
    if locked.voided_at is not None:
        return locked
    locked.voided_at = timezone.now()
    locked.voided_by = actor
    locked.save()
    return locked


@transaction.atomic
def restore_attendance(actor: object, attendance: Attendance) -> Attendance:
    locked = (
        Attendance.objects.select_for_update()
        .select_related("registration__event__organization")
        .get(pk=attendance.pk)
    )
    _require_event_manager(actor, locked.registration.event)
    if locked.voided_at is None:
        return locked
    locked.voided_at = None
    locked.restored_at = timezone.now()
    locked.restored_by = actor
    locked.save()
    return locked


def visible_events_for(user: object, *, context: object | None = None) -> QuerySet[Event]:
    queryset = Event.objects.filter(
        status=Event.Status.PUBLISHED,
        organization__status=Organization.Status.ACTIVE,
    )
    if not getattr(user, "is_authenticated", False):
        return queryset.filter(
            audience=Event.Audience.CAMPUS,
            organization__visibility=Organization.Visibility.LISTED,
        )
    if _is_staff(user):
        return queryset
    organization_visible = Q(organization__visibility=Organization.Visibility.LISTED) | Q(
        organization__memberships__user=user,
        organization__memberships__state=Membership.State.ACTIVE,
    )
    audience_visible = Q(audience=Event.Audience.CAMPUS) | Q(
        audience=Event.Audience.MEMBER,
        organization__memberships__user=user,
        organization__memberships__state=Membership.State.ACTIVE,
    )
    if context is not None:
        return queryset.filter(
            audience_visible & (organization_visible | Q(context_associations__context=context))
        ).distinct()
    return queryset.filter(organization_visible & audience_visible).distinct()


def _grant_has_instructor_role(grant: object) -> bool:
    return has_elevated_role(grant)


def _grant_is_valid(
    grant: object,
    actor: object,
    context: object,
    *,
    current_session_key: str | None,
) -> bool:
    return launch_grant_is_valid_for_context(
        grant,
        actor,
        context,
        current_session_key=current_session_key,
    )


@transaction.atomic
def associate_event(
    actor: object,
    context: object,
    event: Event,
    *,
    launch_grant: object | None = None,
    current_session_key: str | None = None,
) -> ContextEvent:
    locked = Event.objects.select_for_update().select_related("organization").get(pk=event.pk)
    if not can_view_event(actor, locked):
        raise PermissionDenied("Only currently visible published events can be associated.")
    if (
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
