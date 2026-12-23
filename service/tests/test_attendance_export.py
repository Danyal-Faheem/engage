"""Tests for instructor attendance CSV export and course attendance summary."""

from __future__ import annotations

import csv
import datetime
import io
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.api.views import _sanitize_csv_cell
from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    ExternalUser,
    Program,
)
from engage.events.models import Event
from engage.events.services import (
    cancel_event,
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
    void_attendance,
)
from engage.identity.models import LoginProvider
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    appoint_officer,
    create_membership_for_staff,
    create_organization,
    ensure_space,
)


@pytest.fixture
def api_client() -> APIClient:
    """Fixture providing an unauthenticated APIClient."""
    return APIClient()


@pytest.fixture
def staff_user(db: Any) -> User:
    """Fixture providing a campus staff user."""
    return User.objects.create_user(
        email="staff@campus.edu",
        display_name="Staff Admin",
        is_staff=True,
    )


@pytest.fixture
def officer_user(db: Any) -> User:
    """Fixture providing an officer user."""
    return User.objects.create_user(
        email="officer@campus.edu",
        display_name="Club Officer",
        is_staff=False,
    )


@pytest.fixture
def member_user(db: Any) -> User:
    """Fixture providing an ordinary member user."""
    return User.objects.create_user(
        email="member@campus.edu",
        display_name="Club Member",
        is_staff=False,
    )


@pytest.fixture
def other_user(db: Any) -> User:
    """Fixture providing an unaffiliated user."""
    return User.objects.create_user(
        email="other@campus.edu",
        display_name="Other User",
        is_staff=False,
    )


@pytest.fixture
def club_org(staff_user: User, officer_user: User, member_user: User) -> Organization:
    """Fixture providing a standard student club with officer and member."""
    org = create_organization(
        staff_user,
        slug="chess-club",
        name="Chess Club",
        kind=Organization.Kind.CLUB,
    )
    m_officer = create_membership_for_staff(
        staff_user, org, officer_user, state=Membership.State.ACTIVE
    )
    appoint_officer(staff_user, m_officer, title="President")
    create_membership_for_staff(staff_user, org, member_user, state=Membership.State.ACTIVE)
    return org


@pytest.fixture
def club_event(staff_user: User, club_org: Organization) -> Event:
    """Fixture providing a published club event."""
    now = timezone.now()
    event = create_event(
        staff_user,
        club_org,
        title="Weekly Blitz",
        starts_at=now + datetime.timedelta(days=1),
        ends_at=now + datetime.timedelta(days=1, hours=2),
        timezone="America/New_York",
    )
    return publish_event(staff_user, event)


@pytest.fixture
def login_provider(db: Any, monkeypatch: pytest.MonkeyPatch) -> LoginProvider:
    """Fixture providing a LoginProvider."""
    monkeypatch.setenv("LMS_SECRET_ENV", "secret-val")
    return LoginProvider.objects.create(
        kind="openedx",
        name="LMS Provider",
        base_url="https://lms.example.edu",
        client_id="oauth-client",
        client_secret_env="LMS_SECRET_ENV",
    )


@pytest.fixture
def connector(login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch) -> Connector:
    """Fixture providing an LMS Connector."""
    monkeypatch.setenv("ENGAGE_CONNECTOR_SECRET", "super-secret")
    return Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Test LMS",
        login_provider=login_provider,
        base_url="https://lms.example.edu",
        internal_base_url="http://lms:8000",
        client_id="conn-client",
        client_secret_env="ENGAGE_CONNECTOR_SECRET",
        create_course_spaces=True,
        create_group_spaces=True,
    )


@pytest.fixture
def course_space_and_event(
    staff_user: User, officer_user: User, connector: Connector
) -> tuple[Course, Organization, Event]:
    """Fixture providing a Course, its course space, and a course event."""
    course = Course.objects.create(
        connector=connector,
        external_id="course-v1:Engage+ENG101+Demo",
        title="Engineering 101",
        short_code="ENG101",
        tracked=True,
    )
    space = ensure_space(course)
    m_officer = create_membership_for_staff(
        staff_user, space, officer_user, state=Membership.State.ACTIVE
    )
    appoint_officer(staff_user, m_officer, title="Instructor")

    now = timezone.now()
    event = create_event(
        staff_user,
        space,
        title="Lab Lecture 1",
        starts_at=now + datetime.timedelta(days=1),
        ends_at=now + datetime.timedelta(days=1, hours=2),
        timezone="America/Chicago",
    )
    event = publish_event(staff_user, event)
    return course, space, event


@pytest.mark.django_db
def test_csv_export_permissions(
    api_client: APIClient,
    club_event: Event,
    member_user: User,
    officer_user: User,
    staff_user: User,
    other_user: User,
) -> None:
    """Verify permissions: anonymous 403, member 403, officer 200, staff 200."""
    url = f"/api/v1/events/{club_event.id}/attendance.csv"

    # Anonymous -> 403 (DRF's SessionAuthentication has no auth header, so never 401)
    resp = api_client.get(url)
    assert resp.status_code == status.HTTP_403_FORBIDDEN

    # Unaffiliated user -> 403
    api_client.force_authenticate(user=other_user)
    resp = api_client.get(url)
    assert resp.status_code == status.HTTP_403_FORBIDDEN

    # Ordinary club member -> 403
    api_client.force_authenticate(user=member_user)
    resp = api_client.get(url)
    assert resp.status_code == status.HTTP_403_FORBIDDEN

    # Club officer -> 200
    api_client.force_authenticate(user=officer_user)
    resp = api_client.get(url)
    assert resp.status_code == status.HTTP_200_OK
    assert "text/csv" in resp["Content-Type"]
    assert f'filename="attendance-{club_event.id}.csv"' in resp["Content-Disposition"]

    # Staff -> 200
    api_client.force_authenticate(user=staff_user)
    resp = api_client.get(url)
    assert resp.status_code == status.HTTP_200_OK


@pytest.mark.django_db
def test_formula_injection_guard(
    api_client: APIClient,
    club_event: Event,
    officer_user: User,
    staff_user: User,
) -> None:
    """Verify formula injection characters (=, +, -, @) are escaped with a leading single quote."""
    # Direct cell sanitizer unit tests
    assert _sanitize_csv_cell(" =1+1") == "' =1+1"
    assert _sanitize_csv_cell("\t=CMD") == "'\t=CMD"
    assert _sanitize_csv_cell("\tCMD") == "'\tCMD"
    assert _sanitize_csv_cell("\r+999") == "'\r+999"
    assert _sanitize_csv_cell("Normal Name") == "Normal Name"
    assert _sanitize_csv_cell("") == ""
    assert _sanitize_csv_cell(None) == ""

    # Create attendees with dangerous display names including leading whitespace/tabs
    u_equal = User.objects.create_user(email="eq@campus.edu", display_name="=CMD|' /C calc'!A0")
    u_plus = User.objects.create_user(email="pl@campus.edu", display_name="+123456789")
    u_minus = User.objects.create_user(email="min@campus.edu", display_name="-DangerFormula")
    u_at = User.objects.create_user(email="at@campus.edu", display_name="@SUM(1,2)")
    u_space_equal = User.objects.create_user(email="speq@campus.edu", display_name=" =1+1")
    u_tab_cmd = User.objects.create_user(email="tabcmd@campus.edu", display_name="\t=CMD")
    u_safe = User.objects.create_user(email="safe@campus.edu", display_name="Alice Safe")

    for u in [u_equal, u_plus, u_minus, u_at, u_space_equal, u_tab_cmd, u_safe]:
        create_membership_for_staff(
            staff_user, club_event.organization, u, state=Membership.State.ACTIVE
        )
        reg = register_for_event(club_event, u)
        check_in_registration(officer_user, reg)

    api_client.force_authenticate(user=officer_user)
    url = f"/api/v1/events/{club_event.id}/attendance.csv"
    resp = api_client.get(url)
    assert resp.status_code == status.HTTP_200_OK

    content = b"".join(resp.streaming_content).decode("utf-8")
    reader = csv.reader(io.StringIO(content))
    rows = list(reader)
    header = rows[0]
    assert header == ["display_name", "registration_status", "checked_in_at", "voided", "source"]

    names = [row[0] for row in rows[1:]]
    assert "'=CMD|' /C calc'!A0" in names
    assert "'+123456789" in names
    assert "'-DangerFormula" in names
    assert "'@SUM(1,2)" in names
    assert "' =1+1" in names
    assert "'\t=CMD" in names
    assert "Alice Safe" in names


@pytest.mark.django_db
def test_timezone_formatting(
    api_client: APIClient,
    club_event: Event,
    officer_user: User,
    member_user: User,
) -> None:
    """Verify checked_in_at timestamp is formatted in event timezone."""
    reg = register_for_event(club_event, member_user)
    fixed_utc = datetime.datetime(2026, 11, 2, 14, 30, 0, tzinfo=datetime.UTC)
    check_in_registration(officer_user, reg, checked_in_at=fixed_utc)

    api_client.force_authenticate(user=officer_user)
    url = f"/api/v1/events/{club_event.id}/attendance.csv"
    resp = api_client.get(url)
    assert resp.status_code == status.HTTP_200_OK

    content = b"".join(resp.streaming_content).decode("utf-8")
    reader = csv.reader(io.StringIO(content))
    rows = list(reader)
    row = rows[1]

    # In America/New_York (standard time in Nov: UTC-5)
    expected_local = fixed_utc.astimezone(ZoneInfo("America/New_York")).isoformat()
    assert row[2] == expected_local
    assert row[3] == "false"  # not voided


@pytest.mark.django_db
def test_lms_username_column_course_space_vs_regular_club(
    api_client: APIClient,
    club_event: Event,
    course_space_and_event: tuple[Course, Organization, Event],
    officer_user: User,
    member_user: User,
    connector: Connector,
    staff_user: User,
) -> None:
    """Verify lms_username column is present on course spaces and absent on clubs."""
    course, space, course_event = course_space_and_event

    # 1. On regular club: no lms_username column
    register_for_event(club_event, member_user)
    api_client.force_authenticate(user=officer_user)
    resp_club = api_client.get(f"/api/v1/events/{club_event.id}/attendance.csv")
    content_club = b"".join(resp_club.streaming_content).decode("utf-8")
    header_club = list(csv.reader(io.StringIO(content_club)))[0]
    assert header_club == [
        "display_name",
        "registration_status",
        "checked_in_at",
        "voided",
        "source",
    ]

    # 2. On course space: lms_username column present with Subquery value
    create_membership_for_staff(staff_user, space, member_user, state=Membership.State.ACTIVE)
    ExternalUser.objects.create(
        connector=connector,
        external_user_id="10101",
        username="student_lms_user",
        user=member_user,
    )
    reg_course = register_for_event(course_event, member_user)
    att = check_in_registration(officer_user, reg_course)
    void_attendance(officer_user, att)

    resp_course = api_client.get(f"/api/v1/events/{course_event.id}/attendance.csv")
    content_course = b"".join(resp_course.streaming_content).decode("utf-8")
    rows_course = list(csv.reader(io.StringIO(content_course)))
    header_course = rows_course[0]
    assert header_course == [
        "display_name",
        "lms_username",
        "registration_status",
        "checked_in_at",
        "voided",
    ]

    data_row = rows_course[1]
    assert data_row[0] == member_user.display_name
    assert data_row[1] == "student_lms_user"
    assert data_row[2] == "registered"
    assert data_row[4] == "true"  # voided is true


@pytest.mark.django_db
def test_constant_query_count_roster_scaling(
    api_client: APIClient,
    course_space_and_event: tuple[Course, Organization, Event],
    officer_user: User,
    connector: Connector,
    staff_user: User,
    django_assert_num_queries: Any,
) -> None:
    """Verify that exporting attendance executes constant queries regardless of roster size."""
    course, space, course_event = course_space_and_event
    api_client.force_authenticate(user=officer_user)
    url = f"/api/v1/events/{course_event.id}/attendance.csv"

    # Seed 2 attendees
    users: list[User] = []
    for i in range(2):
        u = User.objects.create_user(email=f"scale_{i}@test.edu", display_name=f"Scale {i}")
        create_membership_for_staff(staff_user, space, u, state=Membership.State.ACTIVE)
        ExternalUser.objects.create(
            connector=connector,
            external_user_id=f"ext_scale_{i}",
            username=f"uname_{i}",
            user=u,
        )
        r = register_for_event(course_event, u)
        check_in_registration(officer_user, r)
        users.append(u)

    # Measure queries with 2 attendees. One query loads the event's questions (none here), so the
    # count is 5, and it stays 5 however large the roster grows.
    with django_assert_num_queries(5):
        resp = api_client.get(url)
        assert resp.status_code == status.HTTP_200_OK
        # Consume streaming content
        _ = b"".join(resp.streaming_content)

    # Seed 18 more attendees (total 20)
    for i in range(2, 20):
        u = User.objects.create_user(email=f"scale_{i}@test.edu", display_name=f"Scale {i}")
        create_membership_for_staff(staff_user, space, u, state=Membership.State.ACTIVE)
        ExternalUser.objects.create(
            connector=connector,
            external_user_id=f"ext_scale_{i}",
            username=f"uname_{i}",
            user=u,
        )
        r = register_for_event(course_event, u)
        if i % 2 == 0:
            check_in_registration(officer_user, r)

    # Measure queries with 20 attendees - must still be exactly 5 queries!
    with django_assert_num_queries(5):
        resp = api_client.get(url)
        assert resp.status_code == status.HTTP_200_OK
        _ = b"".join(resp.streaming_content)


@pytest.mark.django_db
def test_course_attendance_summary(
    api_client: APIClient,
    course_space_and_event: tuple[Course, Organization, Event],
    officer_user: User,
    member_user: User,
    staff_user: User,
    other_user: User,
) -> None:
    """Verify course attendance summary endpoint permissions and aggregation counts."""
    course, space, event1 = course_space_and_event
    url = f"/api/v1/courses/{course.id}/attendance-summary/"

    # Create a second event in the course space
    now = timezone.now()
    event2 = create_event(
        staff_user,
        space,
        title="Lab Lecture 2",
        starts_at=now + datetime.timedelta(days=2),
        ends_at=now + datetime.timedelta(days=2, hours=2),
    )
    event2 = publish_event(staff_user, event2)

    # Create a group space under this course with an event
    group = CourseGroup.objects.create(
        course=course,
        kind=CourseGroup.Kind.COHORT,
        external_id="cohort-alpha",
        name="Cohort Alpha",
    )
    group_space = ensure_space(group)
    event_group = create_event(
        staff_user,
        group_space,
        title="Cohort Discussion",
        starts_at=now + datetime.timedelta(days=3),
        ends_at=now + datetime.timedelta(days=3, hours=1),
    )
    event_group = publish_event(staff_user, event_group)

    # Register attendees to event 1: 3 registered, 2 attended
    attendees: list[User] = []
    for i in range(3):
        u = User.objects.create_user(email=f"att_{i}@test.edu", display_name=f"Att {i}")
        create_membership_for_staff(staff_user, space, u, state=Membership.State.ACTIVE)
        r = register_for_event(event1, u)
        if i < 2:
            check_in_registration(officer_user, r)
        attendees.append(u)

    # Event 2 has 0 registrations
    # Group event has 1 registration and 1 attendance
    create_membership_for_staff(
        staff_user, group_space, attendees[0], state=Membership.State.ACTIVE
    )
    r_grp = register_for_event(event_group, attendees[0])
    check_in_registration(staff_user, r_grp)

    # Anonymous -> 403
    resp = api_client.get(url)
    assert resp.status_code == status.HTTP_403_FORBIDDEN

    # Learner member -> 403
    api_client.force_authenticate(user=member_user)
    resp = api_client.get(url)
    assert resp.status_code == status.HTTP_403_FORBIDDEN

    # Unaffiliated user -> 403
    api_client.force_authenticate(user=other_user)
    resp = api_client.get(url)
    assert resp.status_code == status.HTTP_403_FORBIDDEN

    # Course officer -> 200
    api_client.force_authenticate(user=officer_user)
    resp = api_client.get(url)
    assert resp.status_code == status.HTTP_200_OK
    data = resp.json()
    # Only the course space's own events: the cohort space's event is a separate organization.
    assert len(data) == 2

    by_title = {item["title"]: item for item in data}
    assert "Cohort Discussion" not in by_title
    assert by_title["Lab Lecture 1"]["registered_count"] == 3
    assert by_title["Lab Lecture 1"]["attended_count"] == 2
    assert by_title["Lab Lecture 1"]["event_id"] == str(event1.id)

    assert by_title["Lab Lecture 2"]["registered_count"] == 0
    assert by_title["Lab Lecture 2"]["attended_count"] == 0
    assert by_title["Lab Lecture 2"]["event_id"] == str(event2.id)

    # Staff -> 200
    api_client.force_authenticate(user=staff_user)
    resp_staff = api_client.get(url)
    assert resp_staff.status_code == status.HTTP_200_OK


@pytest.mark.django_db
def test_course_attendance_summary_counts_published_events_only(
    api_client: APIClient,
    course_space_and_event: tuple[Course, Organization, Event],
    officer_user: User,
    staff_user: User,
) -> None:
    """A draft, an event waiting for review and a cancelled event are not in the summary."""
    course, space, published = course_space_and_event
    now = timezone.now()
    draft, pending, cancelled = (
        create_event(
            staff_user,
            space,
            title=title,
            starts_at=now + datetime.timedelta(days=2),
            ends_at=now + datetime.timedelta(days=2, hours=2),
        )
        for title in ("Draft", "Waiting", "Cancelled")
    )
    assert draft.status == Event.Status.DRAFT
    Event.objects.filter(pk=pending.pk).update(status=Event.Status.PENDING_REVIEW)
    cancel_event(staff_user, publish_event(staff_user, cancelled))
    api_client.force_authenticate(user=officer_user)

    resp = api_client.get(f"/api/v1/courses/{course.id}/attendance-summary/")

    assert [row["event_id"] for row in resp.json()] == [str(published.id)]


@pytest.mark.django_db
def test_user_without_display_name_exports_uuid_not_email(
    api_client: APIClient,
    club_event: Event,
    officer_user: User,
    staff_user: User,
) -> None:
    """Verify that a user without display_name exports their UUID, never their email."""
    secret_email = "very_private_email_12345@campus.edu"
    u_no_name = User.objects.create_user(
        email=secret_email,
        display_name="",
    )
    create_membership_for_staff(
        staff_user, club_event.organization, u_no_name, state=Membership.State.ACTIVE
    )
    reg = register_for_event(club_event, u_no_name)
    check_in_registration(officer_user, reg)

    api_client.force_authenticate(user=officer_user)
    url = f"/api/v1/events/{club_event.id}/attendance.csv"
    resp = api_client.get(url)
    assert resp.status_code == status.HTTP_200_OK

    content = b"".join(resp.streaming_content).decode("utf-8")
    assert secret_email not in content
    assert str(u_no_name.id) in content


@pytest.mark.django_db
def test_program_space_attendance_export_connector_scoping(
    api_client: APIClient,
    staff_user: User,
    officer_user: User,
    connector: Connector,
    login_provider: LoginProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify attendance export on program spaces scopes LMS usernames through program courses."""
    # Another connector
    monkeypatch.setenv("OTHER_CONNECTOR_SECRET", "other-secret")
    other_conn = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Other LMS",
        login_provider=login_provider,
        base_url="https://other.example.edu",
        internal_base_url="http://other:8000",
        client_id="other-conn-client",
        client_secret_env="OTHER_CONNECTOR_SECRET",
    )

    course = Course.objects.create(
        connector=connector,
        external_id="course-v1:Engage+PROG101+Demo",
        title="Program Course 101",
        short_code="PROG101",
        tracked=True,
    )
    program = Program.objects.create(name="Degree Program")
    program.courses.add(course)
    program_space = ensure_space(program)

    # Officer in program space
    m_officer = create_membership_for_staff(
        staff_user, program_space, officer_user, state=Membership.State.ACTIVE
    )
    appoint_officer(staff_user, m_officer, title="Director")

    # Event in program space
    now = timezone.now()
    event = create_event(
        staff_user,
        program_space,
        title="Program Orientation",
        starts_at=now + datetime.timedelta(days=1),
        ends_at=now + datetime.timedelta(days=1, hours=2),
    )
    event = publish_event(staff_user, event)

    # Student with ExternalUser on the program's connector, and another on other_conn
    student = User.objects.create_user(
        email="prog_student@campus.edu",
        display_name="Program Student",
    )
    create_membership_for_staff(staff_user, program_space, student, state=Membership.State.ACTIVE)
    ExternalUser.objects.create(
        connector=connector,
        external_user_id="prog_ext_1",
        username="correct_program_username",
        user=student,
    )
    ExternalUser.objects.create(
        connector=other_conn,
        external_user_id="other_ext_1",
        username="wrong_other_username",
        user=student,
    )

    reg = register_for_event(event, student)
    check_in_registration(officer_user, reg)

    api_client.force_authenticate(user=officer_user)
    url = f"/api/v1/events/{event.id}/attendance.csv"
    resp = api_client.get(url)
    assert resp.status_code == status.HTTP_200_OK

    content = b"".join(resp.streaming_content).decode("utf-8")
    rows = list(csv.reader(io.StringIO(content)))
    header = rows[0]
    assert header == [
        "display_name",
        "lms_username",
        "registration_status",
        "checked_in_at",
        "voided",
    ]
    data_row = rows[1]
    assert data_row[0] == "Program Student"
    assert data_row[1] == "correct_program_username"
