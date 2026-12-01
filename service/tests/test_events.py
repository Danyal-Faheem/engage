import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.db.models import QuerySet
from django.db.models.deletion import ProtectedError
from django.utils import timezone

from engage.accounts.models import User
from engage.events.calendar import event_calendar
from engage.events.models import Attendance, CheckInAttempt, ContextEvent, Event, Registration
from engage.events.services import (
    CHECKIN_PIN_LENGTH,
    CHECKIN_REFUSED,
    associate_event,
    cancel_event,
    cancel_registration,
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
    restore_attendance,
    revealed_checkin_pin,
    self_check_in,
    visible_events_for,
    void_attendance,
)
from engage.lti.models import LaunchGrant, LTIContext, LTIDeployment, LTIRegistration
from engage.lti.services import ROLE_PREFIX
from engage.organizations.models import Membership, Organization


@pytest.fixture
def staff(db):
    return User.objects.create_user(
        email="staff@example.edu",
        display_name="Campus staff",
        is_staff=True,
    )


@pytest.fixture
def organization(staff):
    return Organization.objects.create(
        slug="debate",
        name="Debate Society",
        created_by=staff,
    )


@pytest.fixture
def draft_event(staff, organization):
    start = datetime(2030, 1, 1, 12, tzinfo=UTC)
    return create_event(
        staff,
        organization,
        title="Annual debate",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        capacity=1,
        location="Auditorium",
    )


@pytest.mark.django_db
def test_capacity_retry_and_registration_permissions(draft_event, staff):
    first = User.objects.create_user(email="first@example.edu")
    second = User.objects.create_user(email="second@example.edu")
    publish_event(staff, draft_event)

    registration = register_for_event(draft_event, first)
    with pytest.raises(ValidationError):
        register_for_event(draft_event, second)
    cancel_registration(first, registration)
    assert register_for_event(draft_event, second).status == Registration.Status.REGISTERED
    with pytest.raises(PermissionDenied):
        cancel_registration(first, Registration.objects.get(event=draft_event, user=second))


@pytest.mark.django_db
def test_attendance_survives_cancellation_and_void_is_not_auto_restored(draft_event, staff):
    user = User.objects.create_user(email="learner@example.edu")
    publish_event(staff, draft_event)
    registration = register_for_event(draft_event, user)
    attendance = check_in_registration(staff, registration)
    cancel_registration(user, registration)
    register_for_event(draft_event, user)
    assert Attendance.objects.get(registration=registration).pk == attendance.pk

    attendance = void_attendance(staff, attendance)
    cancel_registration(user, registration)
    register_for_event(draft_event, user)
    with pytest.raises(ValidationError):
        check_in_registration(staff, registration)
    attendance = restore_attendance(staff, attendance)
    assert not attendance.is_voided


@pytest.mark.django_db
def test_calendar_uid_sequence_and_cancellation(draft_event, staff):
    publish_event(staff, draft_event)
    draft_event.refresh_from_db()
    published = event_calendar(draft_event)
    assert f"event-{draft_event.pk}@engage".encode() in published
    assert b"SEQUENCE:1" in published

    cancel_event(staff, draft_event)
    draft_event.refresh_from_db()
    cancelled = event_calendar(draft_event)
    assert b"STATUS:CANCELLED" in cancelled
    assert b"SEQUENCE:2" in cancelled


@pytest.mark.django_db
def test_event_and_registration_history_are_protected(draft_event, staff):
    user = User.objects.create_user(email="learner@example.edu")
    publish_event(staff, draft_event)
    registration = register_for_event(draft_event, user)

    with pytest.raises(ProtectedError):
        draft_event.organization.delete()
    with pytest.raises(ProtectedError):
        draft_event.delete()
    with pytest.raises(ProtectedError):
        user.delete()
    assert registration.pk


@pytest.mark.django_db
def test_event_association_requires_view_access_and_hides_member_only_context_event(
    staff, organization
):
    instructor = User.objects.create_user(email="instructor@example.edu")
    event = create_event(
        staff,
        organization,
        title="Members only",
        audience=Event.Audience.MEMBER,
        starts_at=datetime(2030, 2, 1, 12, tzinfo=UTC),
        ends_at=datetime(2030, 2, 1, 14, tzinfo=UTC),
    )
    publish_event(staff, event)

    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="engage",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    deployment = LTIDeployment.objects.create(
        registration=registration,
        deployment_id="deployment-1",
    )
    context = LTIContext.objects.create(
        deployment=deployment,
        context_id="course-1",
        title="Campus course",
    )
    grant = LaunchGrant.objects.create(
        user=instructor,
        session_key="session-1",
        registration=registration,
        deployment=deployment,
        context=context,
        resource_link_id="resource-1",
        recognized_roles=[f"{ROLE_PREFIX}Instructor"],
        expires_at=timezone.now() + timedelta(minutes=5),
        elevated_role_expires_at=timezone.now() + timedelta(minutes=5),
    )

    with pytest.raises(PermissionDenied):
        associate_event(
            instructor,
            context,
            event,
            launch_grant=grant,
            current_session_key="session-1",
        )
    with pytest.raises(PermissionDenied):
        associate_event(staff, context, event)

    ContextEvent.objects.create(context=context, event=event, created_by=staff)
    assert event not in visible_events_for(instructor)


@pytest.mark.django_db(transaction=True)
def test_postgres_capacity_lock_allows_one_concurrent_registration(draft_event, staff):
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    users = [
        User.objects.create_user(email="thread-one@example.edu"),
        User.objects.create_user(email="thread-two@example.edu"),
    ]
    publish_event(staff, draft_event)

    def attempt(user_id):
        close_old_connections()
        try:
            user = User.objects.get(pk=user_id)
            register_for_event(Event.objects.get(pk=draft_event.pk), user)
            return True
        except ValidationError:
            return False
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(attempt, (user.pk for user in users)))

    assert outcomes.count(True) == 1
    assert (
        Registration.objects.filter(
            event=draft_event,
            status=Registration.Status.REGISTERED,
        ).count()
        == 1
    )


def _course_context() -> LTIContext:
    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="engage",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="dep-1")
    return LTIContext.objects.create(deployment=deployment, context_id="course-1", title="Course")


@pytest.mark.django_db
def test_course_association_does_not_change_listed_org_event_visibility(staff, organization):
    context = _course_context()
    campus = publish_event(
        staff,
        create_event(
            staff,
            organization,
            title="Open to campus",
            starts_at=datetime(2030, 3, 1, 12, tzinfo=UTC),
            ends_at=datetime(2030, 3, 1, 14, tzinfo=UTC),
        ),
    )
    members_only = publish_event(
        staff,
        create_event(
            staff,
            organization,
            title="Members only",
            audience=Event.Audience.MEMBER,
            starts_at=datetime(2030, 3, 2, 12, tzinfo=UTC),
            ends_at=datetime(2030, 3, 2, 14, tzinfo=UTC),
        ),
    )
    ContextEvent.objects.create(context=context, event=campus, created_by=staff)
    ContextEvent.objects.create(context=context, event=members_only, created_by=staff)
    learner = User.objects.create_user(email="learner@example.edu")
    member = User.objects.create_user(email="member@example.edu")
    Membership.objects.create(organization=organization, user=member, state=Membership.State.ACTIVE)

    learner_events = visible_events_for(learner)
    assert campus in learner_events
    assert members_only not in learner_events
    assert members_only in visible_events_for(member)
    assert members_only in visible_events_for(staff)


@pytest.mark.django_db
def test_generated_checkin_pins_are_six_digits(draft_event, staff, monkeypatch):
    # The Engage keypad (frontend/src/lib/checkin.ts) is built for exactly this length.
    assert CHECKIN_PIN_LENGTH == 6
    assert re.fullmatch(r"\d{6}", revealed_checkin_pin(draft_event))
    monkeypatch.setattr("engage.events.services.secrets.randbelow", lambda _bound: 42)
    padded = create_event(
        staff,
        draft_event.organization,
        title="Zero padded",
        starts_at=draft_event.starts_at,
        ends_at=draft_event.ends_at,
    )
    assert revealed_checkin_pin(padded) == "000042"


def _publish_checkin_event(staff, organization, *, starts_at, capacity=None, audience=None):
    event = create_event(
        staff,
        organization,
        title="Check-in event",
        starts_at=starts_at,
        ends_at=starts_at + timedelta(hours=2),
        capacity=capacity,
        audience=audience or Event.Audience.CAMPUS,
    )
    return publish_event(staff, event)


@pytest.mark.django_db
def test_self_check_in_window_runs_from_thirty_minutes_before_start_until_end(
    staff, organization, monkeypatch
):
    starts_at = timezone.now() + timedelta(days=1)
    event = _publish_checkin_event(staff, organization, starts_at=starts_at)
    early = User.objects.create_user(email="early@example.edu")
    monkeypatch.setattr(timezone, "now", lambda: starts_at - timedelta(minutes=31))
    with pytest.raises(ValidationError, match="opens 30 minutes before"):
        self_check_in(early, event, revealed_checkin_pin(event))

    monkeypatch.setattr(timezone, "now", lambda: starts_at - timedelta(minutes=30))
    attendance = self_check_in(early, event, revealed_checkin_pin(event))
    assert attendance.checked_in_at == starts_at - timedelta(minutes=30)

    late = User.objects.create_user(email="late@example.edu")
    monkeypatch.setattr(timezone, "now", lambda: event.ends_at)
    with pytest.raises(ValidationError, match="opens 30 minutes before"):
        self_check_in(late, event, revealed_checkin_pin(event))


@pytest.mark.django_db
def test_self_check_in_refusals_are_indistinguishable(staff, organization, monkeypatch):
    starts_at = timezone.now() + timedelta(hours=1)
    event = _publish_checkin_event(
        staff, organization, starts_at=starts_at, audience=Event.Audience.MEMBER
    )
    insider = User.objects.create_user(email="insider@example.edu")
    Membership.objects.create(
        organization=organization, user=insider, state=Membership.State.ACTIVE
    )
    outsider = User.objects.create_user(email="outsider@example.edu")
    monkeypatch.setattr(timezone, "now", lambda: starts_at)
    wrong_pin = "1" * 6 if revealed_checkin_pin(event) != "1" * 6 else "2" * 6

    def refusal(user: User, pin: str) -> list[str]:
        with pytest.raises(ValidationError) as excinfo:
            self_check_in(user, event, pin)
        return excinfo.value.messages

    assert refusal(insider, wrong_pin) == [CHECKIN_REFUSED]
    assert refusal(outsider, revealed_checkin_pin(event)) == [CHECKIN_REFUSED]
    assert not Registration.objects.filter(user=outsider).exists()


@pytest.mark.django_db
def test_unpublished_events_refuse_registration_and_self_check_in(staff, organization, monkeypatch):
    starts_at = timezone.now() + timedelta(hours=1)
    monkeypatch.setattr(timezone, "now", lambda: starts_at)
    draft = create_event(
        staff,
        organization,
        title="Unpublished",
        starts_at=starts_at,
        ends_at=starts_at + timedelta(hours=2),
    )
    # Staff can view drafts, so the status rule (not visibility) is what refuses them here.
    with pytest.raises(ValidationError, match="not open for registration"):
        register_for_event(draft, staff)
    with pytest.raises(ValidationError) as excinfo:
        self_check_in(staff, draft, revealed_checkin_pin(draft))
    assert excinfo.value.messages == [CHECKIN_REFUSED]
    assert not Attendance.objects.filter(registration__event=draft).exists()

    published = _publish_checkin_event(staff, organization, starts_at=starts_at)
    learner = User.objects.create_user(email="cancelled-rsvp@example.edu")
    register_for_event(published, learner)
    cancel_event(staff, published)
    with pytest.raises(ValidationError) as excinfo:
        self_check_in(learner, published, revealed_checkin_pin(published))
    assert excinfo.value.messages == [CHECKIN_REFUSED]
    assert not Attendance.objects.filter(registration__event=published).exists()


@pytest.mark.django_db
def test_capped_event_needs_an_active_registration_but_uncapped_allows_walk_ins(
    staff, organization, monkeypatch
):
    starts_at = timezone.now() + timedelta(hours=1)
    monkeypatch.setattr(timezone, "now", lambda: starts_at)
    capped = _publish_checkin_event(staff, organization, starts_at=starts_at, capacity=5)
    walk_in = User.objects.create_user(email="walk-in@example.edu")
    with pytest.raises(ValidationError, match=CHECKIN_REFUSED):
        self_check_in(walk_in, capped, revealed_checkin_pin(capped))
    assert not Registration.objects.filter(user=walk_in).exists()
    rsvp = User.objects.create_user(email="rsvp@example.edu")
    register_for_event(capped, rsvp)
    assert self_check_in(rsvp, capped, revealed_checkin_pin(capped)).checked_in_at == starts_at

    uncapped = _publish_checkin_event(staff, organization, starts_at=starts_at)
    open_walk_in = User.objects.create_user(email="open@example.edu")
    self_check_in(open_walk_in, uncapped, revealed_checkin_pin(uncapped))
    registration = Registration.objects.get(event=uncapped, user=open_walk_in)
    assert registration.status == Registration.Status.REGISTERED


@pytest.mark.django_db
def test_pin_input_is_normalised_before_comparison(staff, organization, monkeypatch):
    monkeypatch.setattr("engage.events.services.secrets.randbelow", lambda _bound: 42)
    starts_at = timezone.now() + timedelta(hours=1)
    monkeypatch.setattr(timezone, "now", lambda: starts_at)
    event = _publish_checkin_event(staff, organization, starts_at=starts_at)
    assert revealed_checkin_pin(event) == "000042"
    for index, pin in enumerate((" 000042 ", 42)):
        user = User.objects.create_user(email=f"ok-{index}@example.edu")
        assert self_check_in(user, event, pin).checked_in_at == starts_at
    for index, pin in enumerate(("\uff10\uff10\uff10\uff10\uff14\uff12", "42x", "", None, True)):
        user = User.objects.create_user(email=f"bad-{index}@example.edu")
        with pytest.raises(ValidationError, match=CHECKIN_REFUSED):
            self_check_in(user, event, pin)


@pytest.mark.django_db
def test_wrong_pins_lock_the_attendee_out_for_ten_minutes(staff, organization, monkeypatch):
    starts_at = timezone.now() + timedelta(hours=1)
    monkeypatch.setattr(timezone, "now", lambda: starts_at)
    event = _publish_checkin_event(staff, organization, starts_at=starts_at)
    learner = User.objects.create_user(email="guesser@example.edu")
    wrong_pin = "1" * 6 if revealed_checkin_pin(event) != "1" * 6 else "2" * 6

    for _ in range(5):
        with pytest.raises(ValidationError, match=CHECKIN_REFUSED):
            self_check_in(learner, event, wrong_pin)
    assert CheckInAttempt.objects.get(event=event, user=learner).failed_count == 5

    with pytest.raises(ValidationError, match=CHECKIN_REFUSED):
        self_check_in(learner, event, revealed_checkin_pin(event))

    monkeypatch.setattr(timezone, "now", lambda: starts_at + timedelta(minutes=10))
    assert self_check_in(learner, event, revealed_checkin_pin(event)).checked_in_at is not None


@pytest.mark.django_db
def test_check_in_attempts_do_not_block_deleting_users_or_events(staff, organization):
    starts_at = timezone.now() + timedelta(minutes=10)
    event = _publish_checkin_event(staff, organization, starts_at=starts_at)
    wrong_pin = "1" * 6 if revealed_checkin_pin(event) != "1" * 6 else "2" * 6
    guesser = User.objects.create_user(email="guesser-deleted@example.edu")
    with pytest.raises(ValidationError, match=CHECKIN_REFUSED):
        self_check_in(guesser, event, wrong_pin)

    guesser.delete()
    assert not CheckInAttempt.objects.filter(event=event).exists()

    other = User.objects.create_user(email="guesser-event@example.edu")
    with pytest.raises(ValidationError, match=CHECKIN_REFUSED):
        self_check_in(other, event, wrong_pin)
    event.delete()
    assert not CheckInAttempt.objects.filter(user=other).exists()


@pytest.mark.django_db
def test_failed_pins_are_capped_per_event_across_accounts(staff, organization, monkeypatch):
    starts_at = timezone.now() + timedelta(hours=1)
    monkeypatch.setattr(timezone, "now", lambda: starts_at)
    event = _publish_checkin_event(staff, organization, starts_at=starts_at)
    wrong_pin = "1" * 6 if revealed_checkin_pin(event) != "1" * 6 else "2" * 6

    # Eleven accounts with five wrong PINs each pass the 50-failure event cap.
    for index in range(11):
        guesser = User.objects.create_user(email=f"guesser-{index}@example.edu")
        for _ in range(5):
            with pytest.raises(ValidationError, match=CHECKIN_REFUSED):
                self_check_in(guesser, event, wrong_pin)

    honest = User.objects.create_user(email="honest@example.edu")
    with pytest.raises(ValidationError, match=CHECKIN_REFUSED):
        self_check_in(honest, event, revealed_checkin_pin(event))

    monkeypatch.setattr(timezone, "now", lambda: starts_at + timedelta(minutes=10))
    assert self_check_in(honest, event, revealed_checkin_pin(event)).checked_in_at is not None


@pytest.mark.django_db(transaction=True)
def test_concurrent_self_check_in_and_cancellation_do_not_deadlock(
    staff, organization, monkeypatch, race
):
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    starts_at = timezone.now() + timedelta(hours=1)
    monkeypatch.setattr(timezone, "now", lambda: starts_at)
    event = _publish_checkin_event(staff, organization, starts_at=starts_at)
    for index in range(5):
        learner = User.objects.create_user(email=f"race-learner-{index}@example.edu")
        registration = register_for_event(event, learner)
        outcomes = race(
            partial(self_check_in, learner, event, revealed_checkin_pin(event)),
            partial(cancel_registration, learner, registration),
        )
        assert all(o is None or isinstance(o, ValidationError) for o in outcomes), outcomes


@pytest.mark.django_db
def test_invalid_timezone_names_are_validation_errors(draft_event):
    for name in ("../etc", "/etc/passwd", "Europe", "x" * 300, "UTC\x00", "Mars/Olympus", ""):
        event = Event(
            organization=draft_event.organization,
            creator=draft_event.creator,
            title="Bad zone",
            starts_at=draft_event.starts_at,
            ends_at=draft_event.ends_at,
            timezone=name,
        )
        with pytest.raises(ValidationError) as excinfo:
            event.clean()
        assert "timezone" in excinfo.value.message_dict, name


@pytest.mark.django_db
def test_database_rejects_events_that_end_before_they_start(draft_event, staff):
    with pytest.raises(IntegrityError), transaction.atomic():
        Event.objects.create(
            organization=draft_event.organization,
            creator=staff,
            title="Backwards",
            starts_at=draft_event.ends_at,
            ends_at=draft_event.starts_at,
        )


@pytest.mark.django_db
def test_self_check_in_and_check_in_lock_the_event_before_registrations(
    staff, organization, monkeypatch
):
    starts_at = timezone.now() + timedelta(hours=1)
    monkeypatch.setattr(timezone, "now", lambda: starts_at)
    event = _publish_checkin_event(staff, organization, starts_at=starts_at)
    learner = User.objects.create_user(email="ordering@example.edu")
    registration = register_for_event(event, learner)
    locked: list[str] = []
    original = QuerySet.select_for_update

    def record(self: QuerySet, *args: Any, **kwargs: Any) -> QuerySet:
        locked.append(self.model.__name__)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", record)
    self_check_in(learner, event, revealed_checkin_pin(event))
    # The user row is locked first, so a self check-in that may create a seat follows the
    # User, Event, Registration order that erasure uses.
    assert locked[:3] == ["User", "Event", "Registration"]

    locked.clear()
    check_in_registration(staff, registration)
    assert locked[:2] == ["Event", "Registration"]
