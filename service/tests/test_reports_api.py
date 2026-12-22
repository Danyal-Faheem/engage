"""Tests for the analytics report API: permissions, suppression, CSV output and query counts."""

from __future__ import annotations

import csv
import datetime
import io
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.connectors.models import Connector, Course
from engage.events.models import Attendance, Event, Registration
from engage.events.services import (
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
)
from engage.feedback.models import EventFeedback
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    appoint_officer,
    create_membership_for_staff,
    create_organization,
)
from engage.reports.models import OrgDailyStats
from engage.reports.services import _breakdown, roll_up_day

DAY = datetime.date(2026, 10, 5)
CAMPUS_URL = "/api/v1/reports/campus/"


def _at(day: datetime.date, hour: int = 18) -> datetime.datetime:
    """Return a UTC datetime on a day at the given hour.

    Args:
        day: The day.
        hour: Hour of day.

    Returns:
        An aware UTC datetime.
    """
    return datetime.datetime.combine(day, datetime.time(hour), tzinfo=datetime.UTC)


def _user(email: str, *, is_staff: bool = False) -> User:
    """Create an account.

    Args:
        email: Login email.
        is_staff: Whether the account is campus staff.

    Returns:
        The user.
    """
    return User.objects.create_user(
        email=email, display_name=email.split("@")[0].title(), is_staff=is_staff
    )


def _event_with_attendees(
    staff: User,
    org: Organization,
    *,
    title: str,
    attendees: list[User],
    category: str = Event.Category.WORKSHOP,
    day: datetime.date = DAY,
) -> Event:
    """Create a published event on a campus day and check in the given people.

    Args:
        staff: Acting staff user.
        org: Hosting organization.
        title: Event title.
        attendees: People who RSVP and check in.
        category: Event category.
        day: Campus day the event starts on.

    Returns:
        The event.
    """
    now = timezone.now()
    event = create_event(
        staff,
        org,
        title=title,
        starts_at=now + datetime.timedelta(days=1),
        ends_at=now + datetime.timedelta(days=1, hours=2),
        category=category,
    )
    event = publish_event(staff, event)
    Event.objects.filter(pk=event.pk).update(starts_at=_at(day), ends_at=_at(day, 20))
    for person in attendees:
        reg = register_for_event(event, person)
        check_in_registration(staff, reg, checked_in_at=_at(day, 18))
    return event


@pytest.fixture
def staff(db: Any) -> User:
    """A campus staff account."""
    return _user("staff@campus.edu", is_staff=True)


@pytest.fixture
def api_client() -> APIClient:
    """An unauthenticated API client."""
    return APIClient()


@pytest.fixture
def club(staff: User) -> Organization:
    """A club with an officer, a member, and three attendees on DAY (suppressed)."""
    org = create_organization(staff, slug="chess", name="Chess Club", kind=Organization.Kind.CLUB)
    officer = _user("officer@campus.edu")
    appoint_officer(
        staff,
        create_membership_for_staff(staff, org, officer, state=Membership.State.ACTIVE),
        title="President",
    )
    _event_with_attendees(
        staff,
        org,
        title="Blitz",
        attendees=[_user(f"a{i}@campus.edu") for i in range(3)],
    )
    return org


@pytest.fixture
def other_club(staff: User) -> Organization:
    """A second club with no activity."""
    return create_organization(staff, slug="film", name="Film Club", kind=Organization.Kind.CLUB)


@pytest.fixture
def rolled_up(club: Organization, other_club: Organization) -> None:
    """Roll up DAY once the fixtures have created their events."""
    roll_up_day(DAY)


@pytest.fixture
def officer(club: Organization) -> User:
    """The officer of the chess club."""
    return User.objects.get(email="officer@campus.edu")


def _window(**extra: str) -> dict[str, str]:
    """Build the query string for a one-day report on DAY.

    Args:
        **extra: Extra query parameters.

    Returns:
        The parameters.
    """
    return {"from": str(DAY), "to": str(DAY), **extra}


@pytest.mark.django_db
def test_anonymous_and_students_are_refused(
    api_client: APIClient, club: Organization, rolled_up: None
) -> None:
    """Anonymous callers and students get 403 on both report endpoints."""
    org_url = f"/api/v1/reports/organizations/{club.pk}/"
    assert api_client.get(CAMPUS_URL, _window()).status_code == status.HTTP_403_FORBIDDEN
    assert api_client.get(org_url, _window()).status_code == status.HTTP_403_FORBIDDEN

    student = _user("student@campus.edu")
    api_client.force_authenticate(user=student)
    assert api_client.get(CAMPUS_URL, _window()).status_code == status.HTTP_403_FORBIDDEN
    assert api_client.get(org_url, _window()).status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_club_member_who_is_not_an_officer_is_refused(
    api_client: APIClient, staff: User, club: Organization
) -> None:
    """A plain member of a club cannot open that club's report."""
    member = _user("plain-member@campus.edu")
    create_membership_for_staff(staff, club, member, state=Membership.State.ACTIVE)
    api_client.force_authenticate(user=member)
    resp = api_client.get(f"/api/v1/reports/organizations/{club.pk}/", _window())
    assert resp.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_officer_sees_own_club_only(
    api_client: APIClient, club: Organization, other_club: Organization, officer: User
) -> None:
    """An officer reads their own club's report and gets 403 for another club."""
    api_client.force_authenticate(user=officer)
    assert (
        api_client.get(f"/api/v1/reports/organizations/{club.pk}/", _window()).status_code
        == status.HTTP_200_OK
    )
    assert (
        api_client.get(f"/api/v1/reports/organizations/{other_club.pk}/", _window()).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert api_client.get(CAMPUS_URL, _window()).status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_staff_sees_every_report(
    api_client: APIClient, staff: User, club: Organization, other_club: Organization
) -> None:
    """Staff reads the campus report and any club's report."""
    api_client.force_authenticate(user=staff)
    assert api_client.get(CAMPUS_URL, _window()).status_code == status.HTTP_200_OK
    assert (
        api_client.get(f"/api/v1/reports/organizations/{other_club.pk}/", _window()).status_code
        == status.HTTP_200_OK
    )


@pytest.mark.django_db
def test_course_space_follows_the_course_manager_rule(api_client: APIClient, staff: User) -> None:
    """A course space report is for its managers. A learner in the space gets 403."""
    space = Organization.objects.create(
        slug="course-lab",
        name="Lab",
        kind=Organization.Kind.COURSE_SPACE,
        visibility=Organization.Visibility.UNLISTED,
        membership_policy=Organization.MembershipPolicy.CLOSED,
    )
    learner = _user("lab-learner@campus.edu")
    create_membership_for_staff(staff, space, learner, state=Membership.State.ACTIVE)
    instructor = _user("instructor@campus.edu")
    appoint_officer(
        staff,
        create_membership_for_staff(staff, space, instructor, state=Membership.State.ACTIVE),
        title="Instructor",
    )
    url = f"/api/v1/reports/organizations/{space.pk}/"
    api_client.force_authenticate(user=learner)
    assert api_client.get(url, _window()).status_code == status.HTTP_403_FORBIDDEN
    api_client.force_authenticate(user=instructor)
    assert api_client.get(url, _window()).status_code == status.HTTP_200_OK


@pytest.mark.django_db
def test_small_counts_are_suppressed_and_totals_are_not(
    api_client: APIClient, staff: User, club: Organization, rolled_up: None
) -> None:
    """Three attendances show as null in the club breakdown. The campus total still says 3."""
    api_client.force_authenticate(user=staff)
    body = api_client.get(CAMPUS_URL, _window()).json()
    assert body["totals"]["attendances"] == 3
    assert body["clubs_by_activity"] == [
        {
            "organization_id": str(club.pk),
            "name": "Chess Club",
            "attendances": None,
            "suppressed": True,
        }
    ]


@pytest.mark.django_db
def test_organization_report_shows_exact_small_counts(
    api_client: APIClient, staff: User, club: Organization, officer: User
) -> None:
    """A club's own report shows exact counts from 1 to 4, in the series, totals and event rows."""
    second = [User.objects.get(email="a0@campus.edu"), User.objects.get(email="a1@campus.edu")]
    _event_with_attendees(staff, club, title="Second", attendees=second)
    roll_up_day(DAY)
    api_client.force_authenticate(user=officer)
    body = api_client.get(f"/api/v1/reports/organizations/{club.pk}/", _window()).json()
    assert body["totals"]["attendances"] == 5
    assert body["totals"]["repeat_attendees"] == 2  # two people attended two events
    assert "repeat_attendees_suppressed" not in body["totals"]
    assert body["series"][0]["attendances"] == 5
    assert len(body["events"]) == 2
    counts = sorted((event["rsvps"], event["attendances"]) for event in body["events"])
    assert counts == [(2, 2), (3, 3)]
    assert all("suppressed" not in event for event in body["events"])


@pytest.mark.django_db
def test_organization_csv_shows_exact_small_counts(
    api_client: APIClient, club: Organization, officer: User, rolled_up: None
) -> None:
    """The club's events CSV shows the three check-ins as 3, not as ``Hidden``."""
    api_client.force_authenticate(user=officer)
    resp = api_client.get(
        f"/api/v1/reports/organizations/{club.pk}/", _window(format="csv", table="events")
    )
    assert resp.status_code == status.HTTP_200_OK
    rows = list(csv.reader(io.StringIO(resp.content.decode("utf-8"))))
    assert rows[0] == ["event_id", "title", "starts_at", "rsvps", "attendances"]
    assert [row[3:] for row in rows[1:]] == [["3", "3"]]


@pytest.mark.django_db
def test_zero_repeat_attendees_is_shown_as_zero(
    api_client: APIClient, club: Organization, officer: User, rolled_up: None
) -> None:
    """Zero is shown as zero: no one repeated."""
    api_client.force_authenticate(user=officer)
    body = api_client.get(f"/api/v1/reports/organizations/{club.pk}/", _window()).json()
    assert body["totals"]["repeat_attendees"] == 0


@pytest.mark.django_db
def test_category_breakdown_suppresses_small_counts(
    api_client: APIClient, staff: User, club: Organization, rolled_up: None
) -> None:
    """A category with one to four events is shown as null."""
    api_client.force_authenticate(user=staff)
    body = api_client.get(CAMPUS_URL, _window()).json()
    assert body["events_by_category"] == [
        {"category": "workshop", "label": "Workshop", "events": None, "suppressed": True}
    ]


@pytest.mark.parametrize(
    ("counts", "visible"),
    [
        ({"a": 15, "b": 9, "c": 3}, {"a": 15}),  # one hidden count is the total minus the rest
        ({"a": 15, "b": 1, "c": 1}, {}),  # the rest is 2, so both are 1
        ({"a": 15, "b": 9, "c": 4, "d": 4}, {"a": 15}),  # the rest is 8, so both are 4
        ({"a": 15, "b": 9, "c": 2, "d": 1}, {"a": 15, "b": 9}),  # the rest is 3: which is 2?
        ({"a": 15, "b": 9}, {"a": 15, "b": 9}),  # nothing to protect
        ({"a": 3}, {}),  # nothing else to hide
        ({}, {}),
    ],
)
def test_breakdown_hides_one_more_row_when_a_small_count_could_be_worked_out(
    counts: dict[str, int], visible: dict[str, int]
) -> None:
    """The total is shown, so subtracting the visible rows must not give away a small count."""
    rows = _breakdown([(name, count, {"name": name}) for name, count in counts.items()])
    assert {row["name"]: row["value"] for row in rows if not row["suppressed"]} == visible
    hidden = [row for row in rows if row["suppressed"]]
    assert all(row["value"] is None for row in hidden)
    assert [row["name"] for row in hidden] == sorted(set(counts) - set(visible))


@pytest.mark.django_db
def test_events_by_category_does_not_give_away_the_hidden_categories(
    api_client: APIClient, staff: User, other_club: Organization
) -> None:
    """17 events, 15 of them workshops: 17 - 15 = 2 would show that both other counts are 1."""
    for category, held in (
        (Event.Category.WORKSHOP, 15),
        (Event.Category.SOCIAL, 1),
        (Event.Category.SPEAKER, 1),
    ):
        for number in range(held):
            _event_with_attendees(
                staff, other_club, title=f"{category} {number}", attendees=[], category=category
            )
    roll_up_day(DAY)
    api_client.force_authenticate(user=staff)

    body = api_client.get(CAMPUS_URL, _window()).json()
    assert body["totals"]["events_held"] == 17
    assert [(row["label"], row["events"]) for row in body["events_by_category"]] == [
        ("Social", None),
        ("Speaker", None),
        ("Workshop", None),
    ]

    resp = api_client.get(CAMPUS_URL, _window(format="csv", table="categories"))
    # The hidden 15 is not under 5, so the cells must not say so.
    assert list(csv.reader(io.StringIO(resp.content.decode("utf-8")))) == [
        ["category", "events"],
        ["Social", "Hidden"],
        ["Speaker", "Hidden"],
        ["Workshop", "Hidden"],
    ]


@pytest.mark.django_db
def test_csv_escapes_formulas_and_suppresses_small_counts(
    api_client: APIClient, staff: User, club: Organization, other_club: Organization
) -> None:
    """A club name that starts with a formula is escaped, and small counts read ``Hidden``."""
    evil = create_organization(
        staff, slug="evil", name='=HYPERLINK("x")', kind=Organization.Kind.CLUB
    )
    for org, attending in ((evil, 6), (other_club, 2)):
        _event_with_attendees(
            staff,
            org,
            title="Stunt",
            attendees=[_user(f"{org.slug}{i}@campus.edu") for i in range(attending)],
        )
    roll_up_day(DAY)
    api_client.force_authenticate(user=staff)
    resp = api_client.get(CAMPUS_URL, _window(format="csv", table="clubs"))
    assert resp.status_code == status.HTTP_200_OK
    assert resp["Content-Type"].startswith("text/csv")
    assert "attachment" in resp["Content-Disposition"]
    rows = list(csv.reader(io.StringIO(resp.content.decode("utf-8"))))
    assert rows[0] == ["organization", "attendances"]
    names = {row[0]: row[1] for row in rows[1:]}
    assert names['\'=HYPERLINK("x")'] == "6"
    assert names["Chess Club"] == names["Film Club"] == "Hidden"


@pytest.mark.django_db
def test_club_csv_has_every_club_and_the_screen_does_not_give_one_away(
    api_client: APIClient, staff: User
) -> None:
    """21 active clubs, the last with 3 check-ins: the CSV has all 21 and the screen shows 20.

    The 3 is not on the screen, but it hides the 11 above it in both. Otherwise the screen would
    show the 11 that the CSV hides, and the total would give the 3 away.
    """
    counts = [*range(30, 10, -1), 3]
    clubs = Organization.objects.bulk_create(
        Organization(slug=f"club-{n:02}", name=f"Club {n:02}", kind=Organization.Kind.CLUB)
        for n in range(1, 22)
    )
    OrgDailyStats.objects.bulk_create(
        OrgDailyStats(organization=club, date=DAY, attendances=count)
        for club, count in zip(clubs, counts, strict=True)
    )
    api_client.force_authenticate(user=staff)

    screen = api_client.get(CAMPUS_URL, _window()).json()["clubs_by_activity"]
    resp = api_client.get(CAMPUS_URL, _window(format="csv", table="clubs"))
    rows = list(csv.reader(io.StringIO(resp.content.decode("utf-8"))))[1:]

    assert [row[1] for row in rows] == [*map(str, range(30, 11, -1)), "Hidden", "Hidden"]
    assert [row["name"] for row in screen] == [row[0] for row in rows[:20]]
    assert [row["attendances"] for row in screen] == [*range(30, 11, -1), None]


@pytest.mark.django_db
def test_events_csv_has_every_event_and_the_screen_has_the_last_twenty(
    api_client: APIClient, staff: User, other_club: Organization
) -> None:
    """22 events: the CSV has all of them, with the counts of the oldest one."""
    first = DAY - datetime.timedelta(days=21)
    for number in range(22):
        _event_with_attendees(
            staff,
            other_club,
            title=f"Film {number}",
            attendees=[_user("early@campus.edu")] if number == 0 else [],
            day=first + datetime.timedelta(days=number),
        )
    url = f"/api/v1/reports/organizations/{other_club.pk}/"
    api_client.force_authenticate(user=staff)

    screen = api_client.get(url, _window(**{"from": str(first)})).json()["events"]
    resp = api_client.get(url, _window(**{"from": str(first)}, format="csv", table="events"))
    rows = list(csv.reader(io.StringIO(resp.content.decode("utf-8"))))[1:]

    assert [row[1] for row in rows] == [f"Film {number}" for number in range(21, -1, -1)]
    assert [row["title"] for row in screen] == [row[1] for row in rows[:20]]
    assert rows[-1][3:] == ["1", "1"]
    assert rows[0][3:] == ["0", "0"]


@pytest.mark.django_db
def test_report_csv_downloads_have_their_own_budget(
    api_client: APIClient, staff: User, rolled_up: None
) -> None:
    """Five report CSV downloads use up their own budget, and not the personal data export's."""
    api_client.force_authenticate(user=staff)
    for _ in range(5):
        assert api_client.get(CAMPUS_URL, _window(format="csv")).status_code == status.HTTP_200_OK
    assert (
        api_client.get(CAMPUS_URL, _window(format="csv")).status_code
        == status.HTTP_429_TOO_MANY_REQUESTS
    )
    assert api_client.get("/api/v1/me/export/").status_code == status.HTTP_200_OK


@pytest.mark.django_db
def test_csv_series_and_bad_table_names(
    api_client: APIClient, staff: User, rolled_up: None
) -> None:
    """The series table has a header row. An unknown table name is refused with 400."""
    api_client.force_authenticate(user=staff)
    resp = api_client.get(CAMPUS_URL, _window(format="csv"))
    rows = list(csv.reader(io.StringIO(resp.content.decode("utf-8"))))
    assert rows[0][:4] == ["start", "available", "events_held", "rsvps"]
    assert rows[1][0] == str(DAY)
    assert api_client.get(CAMPUS_URL, _window(format="csv", table="nope")).status_code == (
        status.HTTP_400_BAD_REQUEST
    )


@pytest.mark.django_db
def test_invalid_ranges_are_refused(api_client: APIClient, staff: User) -> None:
    """A malformed date, a reversed range and a range over a year are all 400."""
    api_client.force_authenticate(user=staff)
    assert api_client.get(CAMPUS_URL, {"from": "2026-02-30"}).status_code == 400
    assert api_client.get(CAMPUS_URL, {"from": "2026-10-10", "to": "2026-10-01"}).status_code == 400
    assert api_client.get(CAMPUS_URL, {"from": "2024-01-01", "to": "2026-01-01"}).status_code == 400


@pytest.mark.django_db
def test_future_end_is_clamped_to_yesterday(api_client: APIClient, staff: User) -> None:
    """A range that runs into today or later stops at yesterday, which is the last complete day."""
    api_client.force_authenticate(user=staff)
    today = timezone.localdate()
    body = api_client.get(
        CAMPUS_URL,
        {
            "from": str(today - datetime.timedelta(days=5)),
            "to": str(today + datetime.timedelta(days=9)),
        },
    ).json()
    assert body["end"] == str(today - datetime.timedelta(days=1))


@pytest.mark.django_db
def test_long_ranges_are_weekly(api_client: APIClient, staff: User) -> None:
    """A range longer than 90 days is bucketed by week, starting on Monday."""
    api_client.force_authenticate(user=staff)
    body = api_client.get(CAMPUS_URL, {"from": "2026-01-01", "to": "2026-06-30"}).json()
    assert body["granularity"] == "week"
    assert all(
        datetime.date.fromisoformat(point["start"]).weekday() == 0 for point in body["series"]
    )


@pytest.mark.django_db
def test_days_without_a_rollup_are_null_not_zero(api_client: APIClient, staff: User) -> None:
    """A day that has not been rolled up is reported as unavailable with null counts."""
    api_client.force_authenticate(user=staff)
    body = api_client.get(CAMPUS_URL, _window()).json()
    assert body["days_missing"] == 1
    assert body["data_through"] is None
    assert body["series"][0]["available"] is False
    assert body["series"][0]["attendances"] is None


@pytest.mark.django_db
def test_csv_downloads_are_rate_limited_and_json_is_not(
    api_client: APIClient, staff: User, rolled_up: None
) -> None:
    """Five CSV downloads an hour, then 429. The JSON report is not counted against that."""
    api_client.force_authenticate(user=staff)
    for _ in range(5):
        assert api_client.get(CAMPUS_URL, _window(format="csv")).status_code == 200
    assert api_client.get(CAMPUS_URL, _window(format="csv")).status_code == 429
    for _ in range(3):
        assert api_client.get(CAMPUS_URL, _window()).status_code == 200


@pytest.mark.django_db
def test_campus_report_query_count_does_not_grow_with_clubs(
    api_client: APIClient, staff: User
) -> None:
    """Adding clubs and events leaves the number of queries for the campus report unchanged."""
    api_client.force_authenticate(user=staff)

    def run_report() -> int:
        with CaptureQueriesContext(connection) as ctx:
            resp = api_client.get(CAMPUS_URL, _window())
        assert resp.status_code == status.HTTP_200_OK
        return len(ctx.captured_queries)

    def add_club(slug: str, attendees: int) -> None:
        org = create_organization(staff, slug=slug, name=slug.title(), kind=Organization.Kind.CLUB)
        _event_with_attendees(
            staff,
            org,
            title=f"{slug} night",
            attendees=[_user(f"{slug}-{i}@campus.edu") for i in range(attendees)],
        )

    add_club("first", 6)
    roll_up_day(DAY)
    small = run_report()
    for index in range(4):
        add_club(f"more-{index}", 6 + index)
    roll_up_day(DAY)
    large = run_report()
    assert small == large


@pytest.fixture
def course(db: Any) -> Course:
    """A course with an empty course space."""
    space = Organization.objects.create(
        slug="lab",
        name="Lab",
        kind=Organization.Kind.COURSE_SPACE,
        visibility=Organization.Visibility.UNLISTED,
        membership_policy=Organization.MembershipPolicy.CLOSED,
    )
    connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX, name="LMS", base_url="https://lms.example.edu"
    )
    return Course.objects.create(
        connector=connector, external_id="course-v1:Campus+LAB+1", title="Lab", space=space
    )


def _fill_course_space(course: Course, *, people: list[User], events: int) -> None:
    """Add people to a course space, and events on DAY that all of them checked in to.

    Args:
        course: The course whose space is filled.
        people: The new members.
        events: How many events to add.
    """
    space = course.space
    Membership.objects.bulk_create(
        Membership(
            organization=space, user=person, state=Membership.State.ACTIVE, decision_at=_at(DAY)
        )
        for person in people
    )
    added = Event.objects.bulk_create(
        Event(
            organization=space,
            creator=people[0],
            title=f"Lab {number}",
            status=Event.Status.PUBLISHED,
            starts_at=_at(DAY),
            ends_at=_at(DAY, 20),
        )
        for number in range(events)
    )
    registrations = Registration.objects.bulk_create(
        Registration(event=event, user=person) for event in added for person in people
    )
    Attendance.objects.bulk_create(
        Attendance(registration=registration, checked_in_at=_at(DAY))
        for registration in registrations
    )


@pytest.mark.django_db
def test_course_report_leaves_out_people_who_opted_out(
    api_client: APIClient, staff: User, course: Course
) -> None:
    """Someone who turned off course signals is in none of the report's figures."""
    opted_out = _user("private@campus.edu")
    opted_out.share_course_signals = False
    opted_out.save()
    _fill_course_space(course, people=[_user("open@campus.edu"), opted_out], events=2)
    roll_up_day(DAY)
    api_client.force_authenticate(user=staff)

    body = api_client.get(f"/api/v1/reports/organizations/{course.space_id}/", _window()).json()

    assert body["totals"] == {
        "events_held": 2,
        "rsvps": 2,
        "attendances": 2,
        "no_shows": 0,
        "no_show_rate": 0.0,
        "unique_attendees": 1,
        "repeat_attendees": 1,
    }
    assert body["series"][0]["active_members"] == body["series"][0]["new_members"] == 1
    assert [(row["rsvps"], row["attendances"]) for row in body["events"]] == [(1, 1), (1, 1)]


@pytest.mark.django_db
def test_no_report_says_anything_about_event_feedback(
    api_client: APIClient, staff: User, course: Course
) -> None:
    """Feedback has its own rules for who sees what and when, so no report carries any of it."""
    urls = [
        (CAMPUS_URL, _window()),
        (CAMPUS_URL, _window(format="csv", table="clubs")),
        (f"/api/v1/reports/organizations/{course.space_id}/", _window()),
        (
            f"/api/v1/reports/organizations/{course.space_id}/",
            _window(format="csv", table="events"),
        ),
        (f"/api/v1/courses/{course.pk}/attendance-summary/", {}),
    ]
    people = [_user(f"p{number}@campus.edu") for number in range(6)]
    _fill_course_space(course, people=people, events=1)
    api_client.force_authenticate(user=staff)

    def read() -> list[bytes]:
        roll_up_day(DAY)
        responses = [api_client.get(url, query) for url, query in urls]
        assert {response.status_code for response in responses} == {status.HTTP_200_OK}
        return [response.content for response in responses]

    before = read()
    EventFeedback.objects.bulk_create(
        EventFeedback(event=Event.objects.get(), user=person, rating=1, comment="Too loud")
        for person in people
    )
    assert read() == before


@pytest.mark.django_db
def test_course_report_query_counts_do_not_grow_with_the_course(
    api_client: APIClient, staff: User, course: Course
) -> None:
    """The report, its events CSV and the attendance summary cost the same for a large course."""
    api_client.force_authenticate(user=staff)
    report = f"/api/v1/reports/organizations/{course.space_id}/"

    def queries(url: str, query: dict[str, str]) -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert api_client.get(url, query).status_code == status.HTTP_200_OK
        return len(ctx.captured_queries)

    def measure() -> tuple[int, int, int]:
        roll_up_day(DAY)
        return (
            queries(report, _window()),
            queries(report, _window(format="csv", table="events")),
            queries(f"/api/v1/courses/{course.pk}/attendance-summary/", {}),
        )

    _fill_course_space(course, people=[_user("first@campus.edu")], events=1)
    small = measure()
    people = User.objects.bulk_create(
        User(email=f"many{number}@campus.edu") for number in range(60)
    )
    _fill_course_space(course, people=people, events=30)
    assert measure() == small
