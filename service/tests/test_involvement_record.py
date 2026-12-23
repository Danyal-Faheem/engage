"""Involvement record: clubs and checked-in club events, grouped by academic term."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.events.models import Attendance, Event, RecordSource, Registration
from engage.events.services import (
    cancel_event,
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
    restore_attendance,
    void_attendance,
)
from engage.imports.models import ImportBatch, ImportedRecord
from engage.organizations.models import Membership, Organization, Term
from engage.organizations.services import (
    approve_membership,
    build_involvement_record,
    create_membership_for_staff,
    create_organization,
    create_record_share,
    decline_membership,
    leave_membership,
    remove_member,
    request_membership,
)


@pytest.fixture
def staff(db: Any) -> User:
    """Return a staff user who creates clubs and events."""
    return User.objects.create_user(
        email="rec-staff@example.edu", display_name="Staff", is_staff=True
    )


@pytest.fixture
def learner(db: Any) -> User:
    """Return the student whose record is built."""
    return User.objects.create_user(email="rec-learner@example.edu", display_name="Ada Lovelace")


@pytest.fixture
def fall(db: Any) -> Term:
    """Return Fall 2026, from 24 August to 18 December inclusive."""
    return Term.objects.create(
        name="Fall 2026", starts_on=date(2026, 8, 24), ends_on=date(2026, 12, 18)
    )


@pytest.fixture
def spring(db: Any) -> Term:
    """Return Spring 2027, from 11 January to 14 May inclusive."""
    return Term.objects.create(
        name="Spring 2027", starts_on=date(2027, 1, 11), ends_on=date(2027, 5, 14)
    )


def _club(
    staff: User, slug: str, *, policy: str = Organization.MembershipPolicy.OPEN
) -> Organization:
    """Create a club.

    Args:
        staff: Actor creating the club.
        slug: URL slug, also used for the name.
        policy: Membership policy of the club.

    Returns:
        The new club.
    """
    return create_organization(
        staff, slug=slug, name=slug.replace("-", " ").title(), membership_policy=policy
    )


def _dated_membership(membership: Membership, **fields: Any) -> Membership:
    """Set a membership's dates directly, so a test controls which term it falls in.

    Args:
        membership: The row to update.
        **fields: Column values to set, such as ``decision_at``.

    Returns:
        The refreshed membership.
    """
    Membership.objects.filter(pk=membership.pk).update(**fields)
    membership.refresh_from_db()
    return membership


def _attend(
    staff: User,
    club: Organization,
    learner: User,
    *,
    title: str,
    starts: datetime,
    checked_in: bool = True,
) -> Event:
    """Create, publish and register for an event, then move it to a fixed date.

    Args:
        staff: Actor creating and checking in.
        club: Hosting organization.
        learner: The student registered for the event.
        title: Event title.
        starts: The start the event is moved to after creation.
        checked_in: Whether the student is checked in.

    Returns:
        The event, now dated ``starts``.
    """
    soon = timezone.now() + timedelta(days=3)
    event = create_event(
        staff, club, title=title, starts_at=soon, ends_at=soon + timedelta(hours=1)
    )
    publish_event(staff, event)
    registration = register_for_event(event, learner)
    if checked_in:
        check_in_registration(staff, registration, checked_in_at=starts)
    Event.objects.filter(pk=event.pk).update(starts_at=starts, ends_at=starts + timedelta(hours=1))
    event.refresh_from_db()
    return event


def _term_names(record: Any) -> list[str]:
    """Return the term group names of a record, in order.

    Args:
        record: An InvolvementRecord.

    Returns:
        The names, such as ``["Spring 2027", "Other"]``.
    """
    return [group["name"] for group in record["terms"]]


def _group(record: Any, name: str) -> Any:
    """Return the group of a record with a given term name.

    Args:
        record: An InvolvementRecord.
        name: The term name, or "Other".

    Returns:
        The group.

    Raises:
        AssertionError: If the record has no such group.
    """
    for group in record["terms"]:
        if group["name"] == name:
            return group
    raise AssertionError(f"no {name!r} group in {_term_names(record)}")


@pytest.mark.django_db
def test_clubs_and_events_are_grouped_under_their_term(
    staff: User, learner: User, fall: Term, spring: Term
) -> None:
    """Each club and event goes under the term that holds its date, newest term first."""
    robotics = _club(staff, "robotics")
    chess = _club(staff, "chess")
    _dated_membership(
        create_membership_for_staff(
            staff,
            robotics,
            learner,
            role=Membership.Role.OFFICER,
            state=Membership.State.ACTIVE,
            officer_title="President",
        ),
        decision_at=datetime(2026, 9, 10, 12, tzinfo=UTC),
    )
    _dated_membership(
        create_membership_for_staff(staff, chess, learner),
        decision_at=datetime(2027, 2, 1, 12, tzinfo=UTC),
    )
    _attend(
        staff, robotics, learner, title="Build night", starts=datetime(2026, 10, 5, 18, tzinfo=UTC)
    )
    _attend(staff, chess, learner, title="Spring open", starts=datetime(2027, 3, 2, 18, tzinfo=UTC))

    record = build_involvement_record(learner)

    assert _term_names(record) == ["Spring 2027", "Fall 2026"]
    spring_group = _group(record, "Spring 2027")
    fall_group = _group(record, "Fall 2026")
    assert [club["organization_slug"] for club in spring_group["clubs"]] == ["chess"]
    assert [club["organization_slug"] for club in fall_group["clubs"]] == ["robotics"]
    assert [event["title"] for event in spring_group["events"]] == ["Spring open"]
    assert [event["title"] for event in fall_group["events"]] == ["Build night"]
    assert spring_group["events"][0]["club_slug"] == "chess"
    assert spring_group["events"][0]["starts_on"] == date(2027, 3, 2)
    assert fall_group["starts_on"] == date(2026, 8, 24)
    assert fall_group["ends_on"] == date(2026, 12, 18)


@pytest.mark.django_db
def test_officer_row_shows_the_position_title(staff: User, learner: User, fall: Term) -> None:
    """An active officer shows the role and the seat's title, not a bare "member"."""
    robotics = _club(staff, "robotics")
    _dated_membership(
        create_membership_for_staff(
            staff,
            robotics,
            learner,
            role=Membership.Role.OFFICER,
            state=Membership.State.ACTIVE,
            officer_title="Treasurer",
        ),
        decision_at=datetime(2026, 9, 10, 12, tzinfo=UTC),
    )

    club = _group(build_involvement_record(learner), "Fall 2026")["clubs"][0]

    assert club["role"] == "officer"
    assert club["position_title"] == "Treasurer"
    assert club["status"] == "active"


@pytest.mark.django_db
def test_officer_seat_term_places_the_row(
    staff: User, learner: User, fall: Term, spring: Term
) -> None:
    """An officer row goes under its seat's term, even when the join date falls in another term."""
    robotics = _club(staff, "robotics")
    membership = _dated_membership(
        create_membership_for_staff(
            staff,
            robotics,
            learner,
            role=Membership.Role.OFFICER,
            state=Membership.State.ACTIVE,
            officer_title="President",
        ),
        decision_at=datetime(2026, 9, 10, 12, tzinfo=UTC),
    )
    Membership.objects.filter(pk=membership.pk).update(term=spring)

    record = build_involvement_record(learner)

    assert [club["organization_slug"] for club in _group(record, "Spring 2027")["clubs"]] == [
        "robotics"
    ]
    assert "Fall 2026" not in _term_names(record)


@pytest.mark.django_db
def test_items_outside_every_term_go_under_other(staff: User, learner: User, fall: Term) -> None:
    """A club joined before any term, or an event on a day in no term, goes under "Other", last."""
    robotics = _club(staff, "robotics")
    chess = _club(staff, "chess")
    _dated_membership(
        create_membership_for_staff(staff, robotics, learner),
        decision_at=datetime(2026, 9, 10, 12, tzinfo=UTC),
    )
    _dated_membership(
        create_membership_for_staff(staff, chess, learner),
        decision_at=datetime(2025, 3, 1, 12, tzinfo=UTC),
    )
    _attend(staff, chess, learner, title="Old meet", starts=datetime(2025, 3, 9, 18, tzinfo=UTC))

    record = build_involvement_record(learner)

    assert _term_names(record) == ["Fall 2026", "Other"]
    other = _group(record, "Other")
    assert other["id"] is None
    assert other["starts_on"] is None
    assert [club["organization_slug"] for club in other["clubs"]] == ["chess"]
    assert [event["title"] for event in other["events"]] == ["Old meet"]


@pytest.mark.django_db
def test_term_end_day_is_in_the_term_and_the_next_day_is_not(
    staff: User, learner: User, fall: Term
) -> None:
    """Both ends of a term are inclusive, so its last day counts and the day after does not."""
    robotics = _club(staff, "robotics")
    _dated_membership(
        create_membership_for_staff(staff, robotics, learner),
        decision_at=datetime(2026, 9, 10, 12, tzinfo=UTC),
    )
    _attend(
        staff, robotics, learner, title="Last day", starts=datetime(2026, 12, 18, 10, tzinfo=UTC)
    )
    _attend(staff, robotics, learner, title="Winter", starts=datetime(2026, 12, 19, 10, tzinfo=UTC))

    record = build_involvement_record(learner)

    assert [event["title"] for event in _group(record, "Fall 2026")["events"]] == ["Last day"]
    assert [event["title"] for event in _group(record, "Other")["events"]] == ["Winter"]


@pytest.mark.django_db
def test_only_checked_in_attendance_is_listed(staff: User, learner: User, fall: Term) -> None:
    """A registration without a check-in is not an attended event."""
    robotics = _club(staff, "robotics")
    _dated_membership(
        create_membership_for_staff(staff, robotics, learner),
        decision_at=datetime(2026, 9, 10, 12, tzinfo=UTC),
    )
    _attend(
        staff, robotics, learner, title="Attended", starts=datetime(2026, 10, 5, 18, tzinfo=UTC)
    )
    _attend(
        staff,
        robotics,
        learner,
        title="Registered only",
        starts=datetime(2026, 10, 6, 18, tzinfo=UTC),
        checked_in=False,
    )

    events = _group(build_involvement_record(learner), "Fall 2026")["events"]

    assert [event["title"] for event in events] == ["Attended"]


@pytest.mark.django_db
def test_attendance_at_a_cancelled_event_is_not_listed(staff: User, learner: User) -> None:
    """A check-in at an event that was later cancelled does not show on the record."""
    robotics = _club(staff, "robotics")
    event = _attend(
        staff,
        robotics,
        learner,
        title="Cancelled build",
        starts=datetime(2026, 9, 10, 12, tzinfo=UTC),
    )
    cancel_event(staff, event)

    events = [
        event for group in build_involvement_record(learner)["terms"] for event in group["events"]
    ]

    assert events == []


@pytest.mark.django_db
def test_voided_attendance_is_excluded_until_restored(
    staff: User, learner: User, fall: Term
) -> None:
    """A voided check-in never shows, and it shows again once the check-in is restored."""
    robotics = _club(staff, "robotics")
    _dated_membership(
        create_membership_for_staff(staff, robotics, learner),
        decision_at=datetime(2026, 9, 10, 12, tzinfo=UTC),
    )
    _attend(
        staff, robotics, learner, title="Disputed", starts=datetime(2026, 10, 5, 18, tzinfo=UTC)
    )
    attendance = Event.objects.get(title="Disputed").registrations.get().attendance

    void_attendance(staff, attendance)
    assert _group(build_involvement_record(learner), "Fall 2026")["events"] == []

    restore_attendance(staff, attendance)
    assert [
        e["title"] for e in _group(build_involvement_record(learner), "Fall 2026")["events"]
    ] == ["Disputed"]


@pytest.mark.django_db
def test_course_spaces_are_excluded(staff: User, learner: User, fall: Term) -> None:
    """Course spaces are LMS enrolments, so neither their membership nor their events appear."""
    course = Organization.objects.create(
        slug="bio-101", name="Biology 101", kind=Organization.Kind.COURSE_SPACE, created_by=staff
    )
    Membership.objects.create(
        organization=course,
        user=learner,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
        decision_at=datetime(2026, 9, 10, 12, tzinfo=UTC),
    )
    _attend(staff, course, learner, title="Lab", starts=datetime(2026, 10, 5, 18, tzinfo=UTC))

    record = build_involvement_record(learner)

    assert record["terms"] == []


@pytest.mark.django_db
def test_pending_declined_removed_and_withdrawn_are_not_listed(
    staff: User, learner: User, fall: Term
) -> None:
    """Only memberships the student actually held appear: active, or approved and later left."""
    approval = _club(staff, "approval-club", policy=Organization.MembershipPolicy.APPROVAL)

    pending = request_membership(approval, learner)
    assert pending.state == Membership.State.PENDING

    withdrawn_club = _club(staff, "withdrawn", policy=Organization.MembershipPolicy.APPROVAL)
    withdrawn = request_membership(withdrawn_club, learner)
    leave_membership(learner, withdrawn)

    declined_club = _club(staff, "declined", policy=Organization.MembershipPolicy.APPROVAL)
    declined = request_membership(declined_club, learner)
    decline_membership(staff, declined)

    removed_club = _club(staff, "removed")
    removed = _dated_membership(
        create_membership_for_staff(staff, removed_club, learner),
        decision_at=datetime(2026, 9, 10, 12, tzinfo=UTC),
    )
    remove_member(staff, removed)

    left_club = _club(staff, "left-after-joining", policy=Organization.MembershipPolicy.APPROVAL)
    approved = request_membership(left_club, learner)
    approve_membership(staff, approved)
    leave_membership(learner, approved)

    record = build_involvement_record(learner)

    listed = [club for group in record["terms"] for club in group["clubs"]]
    assert [(club["organization_slug"], club["status"]) for club in listed] == [
        ("left-after-joining", "left")
    ]


@pytest.mark.django_db
def test_left_club_keeps_its_join_date_and_is_marked_left(
    staff: User, learner: User, fall: Term
) -> None:
    """A club the student left still shows the date they joined, with a "left" status."""
    robotics = _club(staff, "robotics")
    _dated_membership(
        create_membership_for_staff(staff, robotics, learner),
        decision_at=datetime(2026, 9, 10, 12, tzinfo=UTC),
    )
    leave_membership(learner, Membership.objects.get(organization=robotics, user=learner))

    club = _group(build_involvement_record(learner), "Fall 2026")["clubs"][0]

    assert club["status"] == "left"
    assert club["joined_on"] == date(2026, 9, 10)


def _all_clubs(record: Any) -> list[Any]:
    """Return every club row on a record, across all term groups.

    Args:
        record: An InvolvementRecord.

    Returns:
        The club rows, in record order.
    """
    return [club for group in record["terms"] for club in group["clubs"]]


@pytest.mark.django_db
def test_open_club_join_then_leave_stays_on_the_record(staff: User, learner: User) -> None:
    """An open club joined, then left, still shows as left, dated from the day it was joined."""
    chess = _club(staff, "chess")
    membership = request_membership(chess, learner)
    assert membership.state == Membership.State.ACTIVE
    leave_membership(learner, membership)
    membership.refresh_from_db()

    clubs = _all_clubs(build_involvement_record(learner))

    assert [(club["organization_slug"], club["status"]) for club in clubs] == [("chess", "left")]
    assert clubs[0]["joined_on"] == timezone.localdate(membership.decision_at)


@pytest.mark.django_db
def test_open_club_rejoin_moves_the_join_date_to_the_rejoin(staff: User, learner: User) -> None:
    """Rejoining an open club after leaving dates the record from the rejoin, not the first join."""
    chess = _club(staff, "chess")
    membership = request_membership(chess, learner)
    _dated_membership(
        membership,
        created_at=datetime(2026, 9, 1, 12, tzinfo=UTC),
        decision_at=datetime(2026, 9, 10, 12, tzinfo=UTC),
    )
    leave_membership(learner, Membership.objects.get(pk=membership.pk))
    rejoined = request_membership(chess, learner)
    rejoined.refresh_from_db()
    assert rejoined.decision_at is not None

    clubs = _all_clubs(build_involvement_record(learner))

    assert [club["status"] for club in clubs] == ["active"]
    assert clubs[0]["joined_on"] == timezone.localdate(rejoined.decision_at)


@pytest.mark.django_db
def test_archived_club_stays_on_the_record(staff: User, learner: User, fall: Term) -> None:
    """An archived club is history, so the membership and its events still appear."""
    robotics = _club(staff, "robotics")
    _dated_membership(
        create_membership_for_staff(staff, robotics, learner),
        decision_at=datetime(2026, 9, 10, 12, tzinfo=UTC),
    )
    _attend(staff, robotics, learner, title="Finale", starts=datetime(2026, 10, 5, 18, tzinfo=UTC))
    Organization.objects.filter(pk=robotics.pk).update(status=Organization.Status.ARCHIVED)

    group = _group(build_involvement_record(learner), "Fall 2026")

    assert [club["organization_slug"] for club in group["clubs"]] == ["robotics"]
    assert [event["title"] for event in group["events"]] == ["Finale"]


@pytest.mark.django_db
def test_empty_record_has_no_terms(learner: User) -> None:
    """A student with no clubs and no attendance has an empty record."""
    record = build_involvement_record(learner)

    assert record["terms"] == []
    assert record["display_name"] == "Ada Lovelace"


@pytest.mark.django_db
def test_blank_display_name_is_never_the_email(staff: User) -> None:
    """A student with no display name is shown as a neutral label, never by email address."""
    unnamed = User.objects.create_user(email="no-name@example.edu")

    record = build_involvement_record(unnamed)

    assert record["display_name"] == "A student"
    assert "@" not in record["display_name"]


def _import_batch(staff: User, kind: str, label: str) -> ImportBatch:
    """Create the finished batch that a club or event came from."""
    return ImportBatch.objects.create(
        kind=kind,
        source_key=label.lower().replace(" ", "-"),
        source_label=label,
        status=ImportBatch.Status.APPLIED,
        created_by=staff,
    )


def _imported(target: Organization | Event, batch: ImportBatch) -> None:
    """Record that an import wrote a club or an event."""
    ImportedRecord.objects.create(
        source_key=batch.source_key,
        kind=batch.kind,
        source_id=str(target.pk),
        target_model=target._meta.label,
        target_pk=str(target.pk),
        first_batch=batch,
        last_batch=batch,
    )


@pytest.mark.django_db
def test_imported_history_stands_apart_under_its_source(
    staff: User, learner: User, fall: Term
) -> None:
    """A student's imported clubs and events never sit among the check-ins Engage verified."""
    chess, robotics = _club(staff, "chess"), _club(staff, "robotics")
    batch = _import_batch(staff, "clubs", "CampusGroups")
    _imported(chess, batch)
    joined = datetime(2026, 9, 1, 12, tzinfo=UTC)
    for club, origin in (
        (chess, Membership.Origin.IMPORTED),
        (robotics, Membership.Origin.MANUAL),
    ):
        Membership.objects.create(
            organization=club,
            user=learner,
            state=Membership.State.ACTIVE,
            origin=origin,
            decision_at=joined,
        )
    starts_at = datetime(2026, 10, 5, 18, tzinfo=UTC)
    event = Event.objects.create(
        organization=chess,
        title="Open Board",
        creator=staff,
        status=Event.Status.PUBLISHED,
        source=RecordSource.IMPORTED,
        starts_at=starts_at,
        ends_at=starts_at + timedelta(hours=2),
    )
    _imported(event, _import_batch(staff, "events", "CampusGroups"))
    Attendance.objects.create(
        registration=Registration.objects.create(event=event, user=learner),
        source=RecordSource.IMPORTED,
        checked_in_at=starts_at,
    )

    record = build_involvement_record(learner)

    group = _group(record, "Fall 2026")
    assert [club["organization_slug"] for club in group["clubs"]] == ["robotics"]
    assert group["events"] == []
    assert len(record["terms"]) == 1
    (source,) = record["imported"]
    assert source["source_label"] == "CampusGroups"
    assert [club["organization_slug"] for club in source["clubs"]] == ["chess"]
    assert source["clubs"][0]["joined_on"] == date(2026, 9, 1)
    assert [row["title"] for row in source["events"]] == ["Open Board"]

    # A shared record follows the same rules for imported items: no slugs, no unlisted clubs.
    token, _share = create_record_share(learner, expires_in_days=30)
    body = APIClient().get(f"/api/v1/record/{token}/").json()
    (shared,) = body["imported"]
    assert "organization_slug" not in shared["clubs"][0]
    assert "club_slug" not in shared["events"][0]
    Organization.objects.filter(pk=chess.pk).update(visibility=Organization.Visibility.UNLISTED)
    assert APIClient().get(f"/api/v1/record/{token}/").json()["imported"] == []
    assert build_involvement_record(learner)["imported"] != []
