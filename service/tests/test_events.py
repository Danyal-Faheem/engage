import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import close_old_connections, connection
from django.db.models.deletion import ProtectedError
from django.utils import timezone

from engage.accounts.models import User
from engage.events.calendar import event_calendar
from engage.events.models import Attendance, ContextEvent, Event, Registration
from engage.events.services import (
    associate_event,
    cancel_event,
    cancel_registration,
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
    restore_attendance,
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
    assert event not in visible_events_for(instructor, context=context)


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
def test_course_association_exposes_campus_events_only_to_non_members(staff, organization):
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

    learner_events = visible_events_for(learner, context=context)
    assert campus in learner_events
    assert members_only not in learner_events
    assert members_only in visible_events_for(member, context=context)
    assert members_only in visible_events_for(staff, context=context)


@pytest.mark.django_db
def test_generated_checkin_pins_are_six_digits(draft_event, staff, monkeypatch):
    assert re.fullmatch(r"\d{6}", draft_event.checkin_pin)
    monkeypatch.setattr("engage.events.services.secrets.randbelow", lambda _bound: 42)
    assert (
        create_event(
            staff,
            draft_event.organization,
            title="Zero padded",
            starts_at=draft_event.starts_at,
            ends_at=draft_event.ends_at,
        ).checkin_pin
        == "000042"
    )
