"""Webhook announcements from the real service transitions: one per change, and no personal data."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from engage.accounts.models import User
from engage.events.models import Attendance, Event, Registration
from engage.events.services import (
    cancel_event,
    cancel_registration,
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
    restore_attendance,
    revealed_checkin_pin,
    rotate_checkin_pin,
    self_check_in,
    update_event,
    void_attendance,
)
from engage.integrations.models import WebhookEndpoint, WebhookEventType
from engage.integrations.services import WEBHOOK_DELIVER_JOB, create_webhook_endpoint
from engage.jobs.models import Job
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    approve_membership,
    create_organization,
    remove_member,
    request_membership,
)


@pytest.fixture
def staff(db: None) -> User:
    """Return a staff user who runs clubs and events."""
    return User.objects.create_user(
        email="staff-transitions@example.edu", display_name="Staff Member", is_staff=True
    )


@pytest.fixture
def learner(db: None) -> User:
    """Return a learner whose name and email must never reach a webhook body."""
    return User.objects.create_user(
        email="learner-transitions@example.edu", display_name="Learner Person"
    )


@pytest.fixture
def every_event(staff: User) -> WebhookEndpoint:
    """Return an endpoint subscribed to every event type.

    Args:
        staff: Staff user creating the endpoint.

    Returns:
        The endpoint.
    """
    endpoint, _ = create_webhook_endpoint(
        staff,
        name="Everything",
        url="https://8.8.8.8/hook",
        events=list(WebhookEventType.values),
    )
    return endpoint


def _announced() -> list[dict[str, Any]]:
    """Return every queued webhook body, oldest first.

    Returns:
        The decoded JSON body of each delivery job.
    """
    jobs = Job.objects.filter(kind=WEBHOOK_DELIVER_JOB).order_by("created_at", "pk")
    return [json.loads(job.payload["body"]) for job in jobs]


def _types() -> list[str]:
    """Return the event type of every queued webhook, oldest first.

    Returns:
        The list of ``type`` values.
    """
    return [body["type"] for body in _announced()]


def _step(
    capture: Callable[..., Any], action: Callable[..., Any], *args: Any, **kwargs: Any
) -> Any:
    """Run one transition and then its on-commit callbacks, as a committed request would.

    Args:
        capture: The ``django_capture_on_commit_callbacks`` fixture.
        action: The service function to run.
        *args: Positional arguments for the service function.
        **kwargs: Keyword arguments for the service function.

    Returns:
        Whatever the service function returns.
    """
    with capture(execute=True):
        return action(*args, **kwargs)


@pytest.mark.django_db
def test_event_publish_update_and_cancel_are_each_announced_once(
    staff: User,
    every_event: WebhookEndpoint,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """Drafts are silent. Publish, edit of a live event and cancel each queue one delivery."""
    start = timezone.now() + timedelta(days=2)
    club = create_organization(staff, slug="signal-club", name="Signal Club")
    capture = django_capture_on_commit_callbacks
    event = create_event(
        staff,
        club,
        title="Open day",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
    )
    draft = create_event(
        staff,
        club,
        title="Draft only",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
    )
    assert _types() == []

    _step(capture, publish_event, staff, event)
    assert _types() == ["event.published"]
    body = _announced()[0]
    assert set(body) == {"id", "type", "created_at", "data"}
    assert body["data"]["id"] == str(event.pk)
    assert body["data"]["title"] == "Open day"
    assert body["data"]["status"] == Event.Status.PUBLISHED

    _step(capture, update_event, staff, event, title="Open day, renamed")
    assert _types() == ["event.published", "event.updated"]

    _step(capture, update_event, staff, draft, title="Still a draft")
    assert _types() == ["event.published", "event.updated"]

    _step(capture, cancel_event, staff, event)
    assert _types() == ["event.published", "event.updated", "event.cancelled"]
    assert _announced()[-1]["data"]["status"] == Event.Status.CANCELLED
    assert every_event.failure_count == 0


@pytest.mark.django_db
def test_registration_cancellation_and_attendance_are_announced_without_personal_data(
    staff: User,
    learner: User,
    every_event: WebhookEndpoint,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """Registration and attendance deliveries name user ids only, never a name or an email."""
    capture = django_capture_on_commit_callbacks
    club = create_organization(staff, slug="people-club", name="People Club")
    start = timezone.now() + timedelta(days=2)
    event = publish_event(
        staff,
        create_event(
            staff,
            club,
            title="Workshop",
            starts_at=start,
            ends_at=start + timedelta(hours=2),
        ),
    )
    before = len(_types())

    registration = _step(capture, register_for_event, event, learner)
    assert _types()[before:] == ["registration.created"]
    created = _announced()[-1]["data"]
    assert created == {
        "id": str(registration.pk),
        "event_id": str(event.pk),
        "user_id": str(learner.pk),
        "status": Registration.Status.REGISTERED,
    }

    attendance = _step(capture, check_in_registration, staff, registration)
    assert isinstance(attendance, Attendance)
    assert _types()[-1] == "attendance.recorded"

    _step(capture, void_attendance, staff, attendance)
    assert _types()[-1] == "attendance.voided"

    _step(capture, restore_attendance, staff, attendance)
    assert _types()[-1] == "attendance.recorded"

    _step(capture, cancel_registration, learner, registration)
    assert _types()[-1] == "registration.cancelled"

    serialized = json.dumps(_announced())
    assert learner.email not in serialized
    assert learner.display_name not in serialized
    assert staff.email not in serialized


@pytest.mark.django_db
def test_self_check_in_is_announced(
    staff: User,
    learner: User,
    every_event: WebhookEndpoint,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """An attendee who checks in with the event PIN queues one attendance.recorded delivery."""
    capture = django_capture_on_commit_callbacks
    club = create_organization(staff, slug="self-club", name="Self Club")
    start = timezone.now() + timedelta(minutes=10)
    event = publish_event(
        staff,
        create_event(
            staff,
            club,
            title="Now",
            starts_at=start,
            ends_at=start + timedelta(hours=2),
        ),
    )
    rotated = rotate_checkin_pin(staff, event)
    pin = revealed_checkin_pin(rotated)
    _step(capture, register_for_event, event, learner)
    before = len(_types())

    _step(capture, self_check_in, learner, event, pin)

    assert _types()[before:] == ["attendance.recorded"]


@pytest.mark.django_db
def test_membership_changes_are_announced_by_state_and_role(
    staff: User,
    learner: User,
    every_event: WebhookEndpoint,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """Request, approval and removal each queue a membership.changed delivery with ids only."""
    capture = django_capture_on_commit_callbacks
    club = create_organization(staff, slug="member-club", name="Member Club")
    membership = _step(capture, request_membership, club, learner)
    assert _types() == ["membership.changed"]
    first = _announced()[-1]["data"]
    assert first["user_id"] == str(learner.pk)
    assert first["organization_id"] == str(club.pk)
    assert set(first) == {"id", "organization_id", "user_id", "state", "role"}

    if membership.state == Membership.State.PENDING:
        membership = _step(capture, approve_membership, staff, membership)
    _step(capture, remove_member, staff, membership)

    assert _types()[-1] == "membership.changed"
    assert _announced()[-1]["data"]["state"] == Membership.State.REMOVED
    assert learner.email not in json.dumps(_announced())


@pytest.mark.django_db
def test_endpoints_hear_only_the_events_they_subscribe_to(
    staff: User,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """An endpoint subscribed to cancellations alone hears nothing about a publish."""
    capture = django_capture_on_commit_callbacks
    cancel_only, _ = create_webhook_endpoint(
        staff,
        name="Cancels",
        url="https://8.8.8.8/hook",
        events=[WebhookEventType.EVENT_CANCELLED],
    )
    club = create_organization(staff, slug="filter-club", name="Filter Club")
    start = timezone.now() + timedelta(days=3)
    event = create_event(
        staff,
        club,
        title="Filtered",
        starts_at=start,
        ends_at=start + timedelta(hours=1),
    )

    _step(capture, publish_event, staff, event)
    assert not Job.objects.filter(kind=WEBHOOK_DELIVER_JOB).exists()

    _step(capture, cancel_event, staff, event)
    jobs = Job.objects.filter(kind=WEBHOOK_DELIVER_JOB)
    assert [job.payload["endpoint_id"] for job in jobs] == [str(cancel_only.pk)]


@pytest.mark.django_db
def test_members_only_events_and_their_people_are_not_announced(
    staff: User,
    learner: User,
    every_event: WebhookEndpoint,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """Webhooks carry only what the anonymous public sees, so a members-only event is silent."""
    capture = django_capture_on_commit_callbacks
    club = create_organization(staff, slug="members-only-club", name="Members Only Club")
    start = timezone.now() + timedelta(days=2)
    event = create_event(
        staff,
        club,
        title="Members only",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        audience=Event.Audience.MEMBER,
    )

    _step(capture, publish_event, staff, event)
    _step(capture, update_event, staff, event, title="Members only, renamed")
    assert _types() == []

    membership = _step(capture, request_membership, club, learner)
    if membership.state == Membership.State.PENDING:
        membership = _step(capture, approve_membership, staff, membership)
    before = len(_types())
    registration = _step(capture, register_for_event, event, learner)
    _step(capture, check_in_registration, staff, registration)
    _step(capture, cancel_event, staff, event)

    assert _types()[before:] == []


@pytest.mark.django_db
def test_unlisted_clubs_are_not_announced(
    staff: User,
    learner: User,
    every_event: WebhookEndpoint,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """An unlisted club is not in the public directory, so its events and memberships are silent."""
    capture = django_capture_on_commit_callbacks
    club = create_organization(
        staff,
        slug="unlisted-club",
        name="Unlisted Club",
        visibility=Organization.Visibility.UNLISTED,
    )
    start = timezone.now() + timedelta(days=2)
    event = create_event(
        staff,
        club,
        title="Unlisted open day",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
    )

    _step(capture, publish_event, staff, event)
    _step(capture, update_event, staff, event, title="Unlisted open day, renamed")
    _step(capture, cancel_event, staff, event)
    _step(capture, request_membership, club, learner)

    assert _types() == []


@pytest.mark.django_db
def test_course_spaces_are_not_announced_even_for_campus_events(
    staff: User,
    learner: User,
    every_event: WebhookEndpoint,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """A listed course space can host a campus event, but it is not a club, so nothing is sent."""
    capture = django_capture_on_commit_callbacks
    space = create_organization(
        staff,
        slug="course-space-hooks",
        name="Course Space Hooks",
        kind=Organization.Kind.COURSE_SPACE,
    )
    start = timezone.now() + timedelta(days=2)
    event = create_event(
        staff,
        space,
        title="Course session",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        audience=Event.Audience.CAMPUS,
    )

    _step(capture, publish_event, staff, event)
    registration = _step(capture, register_for_event, event, learner)
    _step(capture, check_in_registration, staff, registration)
    _step(capture, cancel_event, staff, event)
    _step(capture, request_membership, space, learner)

    assert _types() == []


@pytest.mark.django_db
def test_a_repeated_check_in_is_announced_once(
    staff: User,
    learner: User,
    every_event: WebhookEndpoint,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """Checking in someone who is already checked in changes nothing, so nothing is sent again."""
    capture = django_capture_on_commit_callbacks
    club = create_organization(staff, slug="repeat-checkin-club", name="Repeat Check-in Club")
    start = timezone.now() + timedelta(days=2)
    event = publish_event(
        staff,
        create_event(
            staff,
            club,
            title="Repeat check-in",
            starts_at=start,
            ends_at=start + timedelta(hours=2),
        ),
    )
    registration = _step(capture, register_for_event, event, learner)

    _step(capture, check_in_registration, staff, registration)
    _step(capture, check_in_registration, staff, registration)

    assert _types().count("attendance.recorded") == 1


@pytest.mark.django_db
def test_a_repeated_self_check_in_is_announced_once(
    staff: User,
    learner: User,
    every_event: WebhookEndpoint,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """An attendee who checks in again with the PIN is not announced a second time."""
    capture = django_capture_on_commit_callbacks
    club = create_organization(staff, slug="repeat-self-club", name="Repeat Self Club")
    start = timezone.now() + timedelta(minutes=10)
    event = publish_event(
        staff,
        create_event(
            staff,
            club,
            title="Repeat self check-in",
            starts_at=start,
            ends_at=start + timedelta(hours=2),
        ),
    )
    pin = revealed_checkin_pin(rotate_checkin_pin(staff, event))
    _step(capture, register_for_event, event, learner)

    _step(capture, self_check_in, learner, event, pin)
    _step(capture, self_check_in, learner, event, pin)

    assert _types().count("attendance.recorded") == 1
