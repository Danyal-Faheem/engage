"""Files of memberships and attendance: what they write, what they leave alone, and no messages."""

from __future__ import annotations

import csv
import io
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test import Client
from django.utils import timezone
from openpyxl import Workbook

from engage.accounts.models import User
from engage.accounts.privacy import erase_user
from engage.audit.models import AuditEvent
from engage.events.models import Attendance, Event, RecordSource, Registration
from engage.events.services import (
    check_in_registration,
    create_event,
    import_attendance,
    publish_event,
    update_event,
    void_attendance,
)
from engage.identity.models import LoginProvider, ProviderAccount
from engage.imports import people
from engage.imports.jobs import run_apply
from engage.imports.models import ImportBatch, ImportedPerson, ImportedSeat
from engage.imports.services import decide_seats
from engage.integrations.models import WebhookEndpoint, WebhookEventType
from engage.integrations.services import WEBHOOK_DELIVER_JOB
from engage.jobs.models import Job
from engage.jobs.services import run_pending_jobs
from engage.notifications.models import Notification
from engage.organizations.models import Membership, OfficerPosition, Organization, Term
from engage.organizations.services import (
    archive_organization,
    build_involvement_record,
    can_manage_organization,
    create_membership_for_staff,
    import_membership,
    leave_membership,
    post_announcement,
    remove_member,
    request_membership,
)
from engage.reports.services import _campus_day_counts
from imports_support import NOTHING, apply, check, check_file, outcome, run, sent, start_apply

SARA = {"source_id": "p-1", "subject": "sub-1", "display_name": "KHAN S"}
TOM = {"source_id": "p-2", "subject": "sub-2", "display_name": "Tom Lee"}
CLUB = {"source_id": "c-1", "name": "Chess Club", "visibility": "listed"}
EVENT = {
    "source_id": "e-1",
    "club_source_id": "c-1",
    "title": "Spring open",
    "starts_at": "2024-04-01 18:00",
    "ends_at": "2024-04-01 20:00",
    "timezone": "America/New_York",
}
MEMBER = {"club_source_id": "c-1", "person_source_id": "p-1"}
OFFICER = {**MEMBER, "role": "officer", "officer_title": "Treasurer"}
CAME = {"event_source_id": "e-1", "person_source_id": "p-1"}


@pytest.fixture
def staff(db: None) -> User:
    """The staff member who runs the import."""
    return User.objects.create_user(
        email="imp-staff@example.edu", display_name="Campus Staff", is_staff=True
    )


@pytest.fixture
def campus(staff: User) -> Organization:
    """A club, two people and a past event, all from the same source."""
    provider = LoginProvider.objects.create(
        kind="openedx",
        name="Open edX",
        base_url="https://lms.example.edu",
        client_id="c",
        client_secret_env="TEST_SECRET",
    )
    run(staff, "clubs", CLUB)
    run(staff, "people", SARA, TOM, login_provider=provider)
    run(staff, "events", EVENT)
    return Organization.objects.get()


def person(subject: str = "sub-1") -> User:
    """Return the account of an imported person."""
    return ProviderAccount.objects.get(external_user_id=subject).user


def seen(batch: ImportBatch) -> dict[str, int]:
    """Return how many rows had each result, without the zeros."""
    return {name: n for name, n in batch.counts.items() if n and name != "written"}


# Memberships


def test_a_member_is_in_the_club_at_once(staff: User, campus: Organization) -> None:
    batch = run(staff, "memberships", {**MEMBER, "joined_on": "2023-09-01"})

    assert outcome(batch) == ("create", [])
    membership = Membership.objects.get()
    assert (membership.organization, membership.user) == (campus, person())
    assert (membership.state, membership.role, membership.origin) == (
        "active",
        "member",
        "imported",
    )
    assert membership.decision_at is not None
    assert timezone.localdate(membership.decision_at) == date(2023, 9, 1)
    assert membership.decision_by is None
    event = AuditEvent.objects.get(action="membership.created")
    assert (event.actor, event.organization_id) == (staff, campus.pk)
    assert event.changes == {
        "user_id": str(person().pk),
        "role": "member",
        "state": "active",
        "source": "import",
        "batch_id": str(batch.pk),
    }


def test_a_member_sees_when_they_joined_and_not_when_the_file_came(
    staff: User, campus: Organization, client: Client
) -> None:
    run(staff, "memberships", {**MEMBER, "joined_on": "2023-09-01"})
    client.force_login(person())

    (membership,) = client.get("/api/v1/me/involvement/").json()["memberships"]

    assert membership["joined_on"] == "2023-09-01"


def test_a_request_that_waits_has_no_join_date(
    staff: User, campus: Organization, client: Client
) -> None:
    """The row can be older than the request, for example when an import made it."""
    run(staff, "memberships", {**MEMBER, "joined_on": "2023-09-01", "left_on": "2024-05-01"})
    Organization.objects.update(membership_policy=Organization.MembershipPolicy.APPROVAL)
    Membership.objects.update(created_at=timezone.now() - timedelta(days=60))
    request_membership(campus, person())
    client.force_login(person())

    (membership,) = client.get("/api/v1/me/involvement/").json()["memberships"]

    assert (membership["state"], membership["joined_on"]) == ("pending", None)


def test_a_member_without_a_date_joined_today_and_one_with_an_end_has_left(
    staff: User, campus: Organization
) -> None:
    run(
        staff,
        "memberships",
        MEMBER,
        {**MEMBER, "person_source_id": "p-2", "joined_on": "2023-09-01", "left_on": "2024-05-01"},
    )

    sara, tom = Membership.objects.get(user=person()), Membership.objects.get(user=person("sub-2"))
    assert sara.decision_at is not None
    assert timezone.localdate(sara.decision_at) == timezone.localdate()
    assert (tom.state, tom.role) == ("left", "member")


def test_the_same_memberships_again_change_nothing(staff: User, campus: Organization) -> None:
    Term.objects.create(name="Spring", starts_on=date(2024, 1, 8), ends_on=date(2024, 5, 10))
    rows = [
        {**OFFICER, "term": "spring", "joined_on": "2023-09-01"},
        {**MEMBER, "person_source_id": "p-2", "joined_on": "2023-09-01", "left_on": "2024-05-01"},
    ]
    first = run(staff, "memberships", *rows)
    before = list(Membership.objects.order_by("pk").values())

    again = run(staff, "memberships", *rows)

    assert seen(first) == {"create": 2, "officer_pending": 1}
    assert seen(again) == {"unchanged": 2}
    assert list(Membership.objects.order_by("pk").values()) == before
    assert ImportedSeat.objects.count() == 1


def test_a_file_never_brings_back_a_member_or_changes_one(
    staff: User, campus: Organization
) -> None:
    """Whatever happened in Engage since the last file wins, in every state."""
    sara, tom = person(), person("sub-2")
    remove_member(staff, create_membership_for_staff(staff, campus, sara))
    leave_membership(tom, create_membership_for_staff(staff, campus, tom))
    before = list(Membership.objects.order_by("pk").values())

    batch = run(staff, "memberships", OFFICER, {**MEMBER, "person_source_id": "p-2"})

    assert outcome(batch, 2) == outcome(batch, 3) == ("skip", [("", "kept")])
    assert list(Membership.objects.order_by("pk").values()) == before
    assert not ImportedSeat.objects.exists()


@pytest.mark.parametrize(
    ("row", "action"),
    [
        ({}, "unchanged"),
        ({"role": "member"}, "unchanged"),
        ({"role": "officer"}, "skip"),
        ({"joined_on": "2020-01-01"}, "skip"),
    ],
)
def test_a_difference_with_a_live_membership_is_reported(
    staff: User, campus: Organization, row: dict[str, str], action: str
) -> None:
    create_membership_for_staff(staff, campus, person())

    assert outcome(run(staff, "memberships", {**MEMBER, **row}))[0] == action


@pytest.mark.parametrize("corrected", ["America/Los_Angeles", "Asia/Karachi"])
def test_a_join_date_is_the_same_day_after_the_campus_time_zone_is_corrected(
    staff: User, campus: Organization, settings: Any, corrected: str
) -> None:
    settings.TIME_ZONE = "UTC"
    run(staff, "memberships", {**MEMBER, "joined_on": "2023-09-01"})

    settings.TIME_ZONE = corrected

    joined_at = Membership.objects.get().decision_at
    assert joined_at is not None
    assert timezone.localdate(joined_at) == date(2023, 9, 1)


def test_somebody_who_joined_this_morning_is_still_imported(
    staff: User, campus: Organization, settings: Any
) -> None:
    """A join date after the row was made would say that the person joined in Engage."""
    hour = timezone.now().astimezone(UTC).hour
    # A zone in which it is not one o'clock at night yet. "GMT+5" is five hours behind.
    settings.TIME_ZONE = f"Etc/GMT{hour if hour <= 12 else hour - 24:+d}"
    today = timezone.localdate()

    run(staff, "memberships", {**MEMBER, "joined_on": today.isoformat()})

    membership = Membership.objects.get()
    assert membership.is_imported_history
    assert membership.decision_at is not None
    assert timezone.localdate(membership.decision_at) == today


def test_someone_who_left_the_club_elsewhere_stays_a_member_here(
    staff: User, campus: Organization
) -> None:
    create_membership_for_staff(staff, campus, person())
    today = timezone.localdate().isoformat()

    batch = run(staff, "memberships", {**MEMBER, "joined_on": today, "left_on": today})

    assert outcome(batch) == ("skip", [("", "kept")])
    assert Membership.objects.get().state == "active"


def test_a_membership_needs_its_club_and_its_person_first(
    staff: User, campus: Organization
) -> None:
    batch = run(
        staff,
        "memberships",
        {**MEMBER, "club_source_id": "c-9"},
        {**MEMBER, "person_source_id": "p-9"},
    )
    elsewhere = run(staff, "memberships", MEMBER, source="other")

    assert outcome(batch, 2) == ("error", [("club_source_id", "unknown")])
    assert outcome(batch, 3) == ("error", [("person_source_id", "unknown")])
    assert outcome(elsewhere) == ("error", [("club_source_id", "unknown")])
    assert not Membership.objects.exists()


def test_what_changed_since_the_check_is_read_again(staff: User, campus: Organization) -> None:
    batch = check(
        staff, "memberships", MEMBER, {**MEMBER, "person_source_id": "p-2", "role": "member"}
    )
    assert seen(batch) == {"create": 2}
    User.objects.filter(pk=person().pk).update(is_active=False)
    archive_organization(staff, campus)

    apply(staff, batch)

    assert outcome(batch, 2) == ("error", [("person_source_id", "closed")])
    assert outcome(batch, 3)[0] == "error"
    assert not Membership.objects.exists()
    assert outcome(run(staff, "memberships", MEMBER)) == ("error", [("person_source_id", "closed")])
    later = run(staff, "memberships", {**MEMBER, "person_source_id": "p-2"})
    assert outcome(later) == ("error", [("club_source_id", "archived")])


def test_an_erased_person_is_gone_from_the_rows_that_wait(
    staff: User, campus: Organization
) -> None:
    batch = check(staff, "memberships", MEMBER, {**MEMBER, "person_source_id": "p-2"})

    erase_user(person(), requested_by=staff)
    apply(staff, batch)

    assert seen(batch) == {"create": 1}
    assert Membership.objects.get().user == person("sub-2")
    assert ImportedPerson.objects.get().source_id == "p-2"


def test_only_staff_import_and_only_into_clubs(staff: User, campus: Organization) -> None:
    space = Organization.objects.create(
        name="Biology", slug="biology", kind=Organization.Kind.COURSE_SPACE
    )
    batch = run(staff, "memberships", MEMBER)

    with pytest.raises(PermissionDenied):
        import_membership(person(), campus, person("sub-2"), batch_id=batch.pk)
    with pytest.raises(ValidationError, match="course space"):
        import_membership(staff, space, person("sub-2"), batch_id=batch.pk)
    with pytest.raises(PermissionDenied):
        import_attendance(person(), Event.objects.get(), {person().pk: None})


def test_a_row_about_the_same_two_things_again_is_an_error_of_the_whole_row(
    staff: User, campus: Organization
) -> None:
    """Neither ID is wrong by itself, and there is no column with an ID of the row."""
    members = check(staff, "memberships", MEMBER, OFFICER, {**MEMBER, "person_source_id": "p-2"})
    came = check(staff, "attendance", CAME, {**CAME, "person_source_id": "p-2"}, CAME)

    assert [outcome(members, number)[0] for number in (2, 3, 4)] == ["create", "error", "create"]
    assert outcome(members, 3) == ("error", [("", "repeated")])
    assert outcome(came, 4) == ("error", [("", "repeated")])
    assert came.rows.get(row_number=4).errors[0]["message"] == "Row 2 has the same IDs."


# Officers


def test_an_officer_row_gives_no_rights_and_waits_for_staff(
    staff: User, campus: Organization
) -> None:
    president = OfficerPosition.objects.create(organization=campus, title="President")
    term = Term.objects.create(name="Spring", starts_on=date(2024, 1, 8), ends_on=date(2024, 5, 10))

    batch = run(
        staff,
        "memberships",
        {**MEMBER, "role": "officer", "position": "president", "term": "SPRING"},
        {**OFFICER, "person_source_id": "p-2"},
    )

    assert seen(batch) == {"create": 2, "officer_pending": 2}
    assert outcome(batch) == ("create", [("role", "seat_waits")])
    for membership in Membership.objects.all():
        assert (membership.role, membership.officer_title) == ("member", "")
        assert not can_manage_organization(membership.user, campus)
    sara, tom = ImportedSeat.objects.order_by("pk")
    assert (sara.officer_title, sara.position, sara.term, sara.outcome) == (
        "President",
        president,
        term,
        "pending",
    )
    assert (tom.officer_title, tom.position, tom.term) == ("Treasurer", None, None)


def test_an_unknown_position_or_term_is_an_error(staff: User, campus: Organization) -> None:
    other = Organization.objects.create(name="Go", slug="go")
    OfficerPosition.objects.create(organization=other, title="President")

    batch = run(
        staff,
        "memberships",
        {**MEMBER, "role": "officer", "position": "President"},
        {**OFFICER, "person_source_id": "p-2", "term": "Fall 1999"},
    )

    assert outcome(batch, 2) == ("error", [("position", "unknown")])
    assert outcome(batch, 3) == ("error", [("term", "unknown")])
    assert not Membership.objects.exists()


@pytest.mark.parametrize("stage", ["waiting", "declined", "appointed"])
@pytest.mark.parametrize(
    ("change", "action"),
    [
        ({}, "unchanged"),
        ({"officer_title": "", "term": ""}, "unchanged"),
        ({"officer_title": "", "position": "TREASURER"}, "unchanged"),
        ({"officer_title": "President"}, "skip"),
        ({"officer_title": "", "position": "President"}, "skip"),
        ({"term": "Next"}, "skip"),
        ({"term": "Never heard of"}, "skip"),
    ],
)
def test_an_officer_with_another_seat_than_the_file_says_is_reported(
    staff: User, campus: Organization, stage: str, change: dict[str, str], action: str
) -> None:
    today = timezone.localdate()
    for name in ("Now", "Next"):
        Term.objects.create(name=name, starts_on=today, ends_on=today + timedelta(days=90))
    row = {**OFFICER, "term": "Now"}
    run(staff, "memberships", row)
    if stage != "waiting":
        assert decide_seats(staff, [ImportedSeat.objects.get().pk], approve=stage == "appointed")
    before = list(Membership.objects.values()), list(ImportedSeat.objects.values())

    batch = run(staff, "memberships", {**row, "position": "", **change})

    assert outcome(batch) == (action, [("role", "kept")] if action == "skip" else [])
    assert (list(Membership.objects.values()), list(ImportedSeat.objects.values())) == before


def test_an_officer_who_left_gets_no_seat(staff: User, campus: Organization) -> None:
    batch = run(
        staff, "memberships", {**OFFICER, "joined_on": "2023-09-01", "left_on": "2024-05-01"}
    )

    assert outcome(batch) == ("create", [("role", "no_seat")])
    assert seen(batch) == {"create": 1, "remarks": 1}
    assert Membership.objects.get().state == "left"
    assert not ImportedSeat.objects.exists()


@pytest.mark.parametrize(
    ("row", "field"),
    [
        ({"officer_title": "Treasurer"}, "role"),
        ({"position": "President", "role": "member"}, "role"),
        ({"role": "officer", "position": "President", "officer_title": "Chair"}, "officer_title"),
        ({"joined_on": "0001-01-01"}, "joined_on"),
        ({"joined_on": "1900-01-01"}, "joined_on"),
        ({"joined_on": "2024-01-01", "left_on": "2999-01-01"}, "left_on"),
        ({"left_on": "2024-05-01"}, "joined_on"),
        ({"joined_on": "2024-05-01", "left_on": "2024-01-01"}, "left_on"),
    ],
)
def test_a_row_that_contradicts_itself_is_an_error(
    staff: User, campus: Organization, row: dict[str, str], field: str
) -> None:
    assert outcome(run(staff, "memberships", {**MEMBER, **row})) == ("error", [(field, "invalid")])


# Attendance


def test_attendance_is_recorded_as_imported(staff: User, campus: Organization) -> None:
    batch = run(
        staff,
        "attendance",
        CAME,
        {**CAME, "person_source_id": "p-2", "checked_in_at": "2024-04-01 18:20"},
    )

    assert seen(batch) == {"create": 2}
    sara, tom = (
        Attendance.objects.get(registration__user=person(subject)) for subject in ("sub-1", "sub-2")
    )
    # 18:00 and 18:20 in New York, which is where the event says it was.
    assert sara.checked_in_at == datetime(2024, 4, 1, 22, tzinfo=UTC)
    assert tom.checked_in_at == datetime(2024, 4, 1, 22, 20, tzinfo=UTC)
    assert {sara.source, tom.source} == {RecordSource.IMPORTED}
    assert sara.checked_in_by is None
    assert sara.registration.status == Registration.Status.REGISTERED
    # A person does not become a member of a club by going to its event.
    assert not Membership.objects.exists()


def test_the_api_tells_imported_history_from_what_engage_recorded(
    staff: User, campus: Organization, client: Client
) -> None:
    run(staff, "attendance", CAME)
    attended = Attendance.objects.get()
    attended.registration.user.unclaimed_since = None
    attended.registration.user.save(update_fields=["unclaimed_since"])
    client.force_login(attended.registration.user)

    event = client.get(f"/api/v1/events/{attended.registration.event_id}/").json()
    (attendance,) = client.get("/api/v1/me/involvement/").json()["attendances"]

    assert event["source"] == attendance["source"] == "imported"


def test_the_attendance_file_of_an_event_says_which_check_ins_were_imported(
    staff: User, campus: Organization, client: Client
) -> None:
    run(staff, "attendance", CAME)
    event = Event.objects.get()
    Attendance.objects.create(
        registration=Registration.objects.create(event=event, user=person("sub-2")),
        checked_in_at=event.starts_at,
    )
    Registration.objects.create(event=event, user=staff)
    client.force_login(staff)

    response = client.get(f"/api/v1/events/{event.pk}/attendance.csv")

    text = b"".join(response.streaming_content).decode()  # type: ignore[attr-defined]
    rows = {row["display_name"]: row["source"] for row in csv.DictReader(io.StringIO(text))}
    assert rows == {"KHAN S": "imported", "Tom Lee": "engage", "Campus Staff": ""}


def test_the_same_attendance_again_changes_nothing(staff: User, campus: Organization) -> None:
    row = {**CAME, "checked_in_at": "2024-04-01T18:20:00-04:00"}
    run(staff, "attendance", row)
    before = list(Attendance.objects.values())

    assert seen(run(staff, "attendance", row)) == {"unchanged": 1}
    assert seen(run(staff, "attendance", CAME)) == {"unchanged": 1}
    changed = run(staff, "attendance", {**CAME, "checked_in_at": "2024-04-01 19:00"})
    assert outcome(changed) == ("skip", [("", "kept")])
    assert list(Attendance.objects.values()) == before


def test_attendance_that_was_voided_or_cancelled_in_engage_stays_so(
    staff: User, campus: Organization
) -> None:
    run(staff, "attendance", CAME)
    void_attendance(staff, Attendance.objects.get())
    event = Event.objects.get()
    Registration.objects.create(event=event, user=person("sub-2"), status="cancelled")

    batch = run(staff, "attendance", CAME, {**CAME, "person_source_id": "p-2"})

    assert outcome(batch, 2) == outcome(batch, 3) == ("skip", [("", "kept")])
    assert Attendance.objects.get().is_voided


@pytest.mark.parametrize(
    ("row", "field", "code"),
    [
        ({"event_source_id": "e-9"}, "event_source_id", "unknown"),
        ({"person_source_id": "p-9"}, "person_source_id", "unknown"),
        ({"checked_in_at": "2999-01-01 10:00"}, "checked_in_at", "upcoming"),
        ({"checked_in_at": "0001-01-01T00:00:00+05:00"}, "checked_in_at", "too_early"),
        ({"checked_in_at": "0001-01-01T00:00:00Z"}, "checked_in_at", "too_early"),
        ({"checked_in_at": "1900-01-01 00:00:00"}, "checked_in_at", "too_early"),
        ({"checked_in_at": "2024-04-01"}, "checked_in_at", "invalid"),
    ],
)
def test_attendance_that_cannot_be_right_is_an_error(
    staff: User, campus: Organization, row: dict[str, str], field: str, code: str
) -> None:
    assert outcome(run(staff, "attendance", {**CAME, **row})) == ("error", [(field, code)])
    assert not Registration.objects.exists()


@pytest.mark.parametrize(
    ("arrived", "is_far"),
    [
        ("2024-03-31 17:59", True),
        ("2024-03-31 18:00", False),
        ("2024-04-02 20:00", False),
        ("2024-04-02 20:01", True),
    ],
)
def test_attendance_far_from_its_event_is_recorded_with_a_remark(
    staff: User, campus: Organization, arrived: str, is_far: bool
) -> None:
    remarks = [("checked_in_at", "far_from_event")] if is_far else []
    batch = check(staff, "attendance", {**CAME, "checked_in_at": arrived})
    assert outcome(batch) == ("create", remarks)

    assert outcome(apply(staff, batch)) == ("create", remarks)

    assert Attendance.objects.count() == 1


def test_a_date_cell_without_a_time_is_read_as_midnight_and_staff_are_told(
    staff: User, campus: Organization
) -> None:
    """A workbook stores a date and midnight on that date in the same way, and so do databases."""
    book = Workbook()
    for row in (
        list(CAME) + ["checked_in_at"],
        ["e-1", "p-1", date(2024, 4, 1)],
        ["e-1", "p-2", "2024-04-01 00:00"],
    ):
        book.active.append(row)
    content = io.BytesIO()
    book.save(content)
    batch = check_file(staff, "attendance", content.getvalue())
    midnight_remark = ("create", [("checked_in_at", "midnight")])
    assert outcome(batch, 2) == outcome(batch, 3) == midnight_remark

    apply(staff, batch)

    assert outcome(batch, 2) == outcome(batch, 3) == midnight_remark
    midnight = datetime(2024, 4, 1, 4, tzinfo=UTC)
    assert set(Attendance.objects.values_list("checked_in_at", flat=True)) == {midnight}
    # Nothing is written the second time, so there is nothing to look at.
    assert outcome(check_file(staff, "attendance", content.getvalue())) == ("unchanged", [])


def test_a_corrected_campus_time_zone_corrects_events_and_assumed_check_ins(
    staff: User, campus: Organization, settings: Any
) -> None:
    party = {**EVENT, "source_id": "e-2", "timezone": ""}
    came = {**CAME, "event_source_id": "e-2"}
    settings.TIME_ZONE = "UTC"
    run(staff, "events", party)
    run(
        staff,
        "attendance",
        came,
        {**came, "person_source_id": "p-2", "checked_in_at": "2024-04-01T18:05Z"},
    )
    void_attendance(staff, Attendance.objects.get(registration__user=person()))
    settings.TIME_ZONE = "America/New_York"

    assert outcome(run(staff, "events", party)) == ("update", [])

    event = Event.objects.get(timezone="America/New_York", registrations__user=person())
    assert event.starts_at == datetime(2024, 4, 1, 22, tzinfo=UTC)
    # The file did not say when Sara came, so she came at the start. Tom's time is from the file.
    times = Attendance.objects.values_list("registration__user", "checked_in_at")
    assert dict(times) == {
        person().pk: event.starts_at,
        person("sub-2").pk: datetime(2024, 4, 1, 18, 5, tzinfo=UTC),
    }
    assert outcome(run(staff, "events", party)) == ("unchanged", [])


def test_only_assumed_check_ins_follow_an_event_that_an_officer_moves(
    staff: User, campus: Organization
) -> None:
    """A time from the file stays, also when it is exactly the start."""
    ada = {"source_id": "p-3", "subject": "sub-3", "display_name": "Ada"}
    run(staff, "people", ada, login_provider=LoginProvider.objects.get())
    run(
        staff,
        "attendance",
        CAME,
        {**CAME, "person_source_id": "p-2", "checked_in_at": "2024-04-01 18:00"},
        {**CAME, "person_source_id": "p-3"},
    )
    event = Event.objects.get()
    start, earlier = event.starts_at, event.starts_at - timedelta(days=1)
    # Staff give the same time in Engage, so it is not assumed any more.
    registration = Registration.objects.get(user=person("sub-3"))
    check_in_registration(staff, registration, checked_in_at=start)

    def times() -> list[datetime | None]:
        """Return when Sara, Tom and Ada came."""
        came = dict(Attendance.objects.values_list("registration__user", "checked_in_at"))
        return [came[person(subject).pk] for subject in ("sub-1", "sub-2", "sub-3")]

    update_event(staff, event, starts_at=earlier)
    assert times() == [earlier, start, start]
    update_event(staff, event, starts_at=start)
    assert times() == [start, start, start]


def test_one_refused_row_does_not_stop_the_others_of_its_event(
    staff: User, campus: Organization
) -> None:
    batch = check(staff, "attendance", CAME, {**CAME, "person_source_id": "p-2"})
    assert seen(batch) == {"create": 2}
    User.objects.filter(pk=person().pk).update(is_active=False)

    apply(staff, batch)

    assert outcome(batch, 2) == ("error", [("person_source_id", "closed")])
    assert outcome(batch, 3) == ("create", [])
    assert Attendance.objects.get().registration.user == person("sub-2")


def test_people_of_an_event_are_tried_one_by_one_when_the_group_fails(
    staff: User, campus: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch = check(staff, "attendance", CAME, {**CAME, "person_source_id": "p-2"})
    real, calls, bad = people.import_attendance, [], person().pk

    def fail_for_one(actor: User, event: Event, arrivals: Any) -> Any:
        """Fail after writing, as a constraint does, whenever one person is in the group."""
        calls.append(len(arrivals))
        recorded = real(actor, event, arrivals)
        if bad in arrivals:
            raise RuntimeError
        return recorded

    monkeypatch.setattr(people, "import_attendance", fail_for_one)
    apply(staff, batch)

    assert calls == [2, 1, 1]
    assert outcome(batch, 2) == ("error", [("", "failed")])
    assert outcome(batch, 3) == ("create", [])
    assert Attendance.objects.get().registration.user == person("sub-2")


def test_two_people_who_turned_out_to_be_one_attended_once(
    staff: User, campus: Organization
) -> None:
    ProviderAccount.objects.filter(external_user_id="sub-2").update(
        provider=LoginProvider.objects.create(
            kind="moodle",
            name="Moodle",
            base_url="https://moodle.example.edu",
            client_id="c",
            client_secret_env="TEST_SECRET",
        ),
        user=person(),
    )
    ImportedPerson.objects.filter(source_id="p-2").update(
        login_provider=LoginProvider.objects.get(kind="moodle")
    )
    batch = check(staff, "attendance", CAME, {**CAME, "person_source_id": "p-2"})

    apply(staff, batch)

    assert outcome(batch, 2) == ("create", [])
    assert outcome(batch, 3) == ("unchanged", [])
    assert Attendance.objects.count() == 1


def test_an_event_of_engage_takes_no_imported_attendance(staff: User, campus: Organization) -> None:
    Event.objects.update(source=RecordSource.ENGAGE)
    assert outcome(run(staff, "attendance", CAME)) == ("error", [("event_source_id", "cancelled")])
    with pytest.raises(ValidationError, match="Only an imported event"):
        import_attendance(staff, Event.objects.get(), {person().pk: None})

    Event.objects.update(source=RecordSource.IMPORTED, status=Event.Status.CANCELLED)
    assert outcome(run(staff, "attendance", CAME)) == ("error", [("event_source_id", "cancelled")])
    with pytest.raises(ValidationError, match="cancelled"):
        import_attendance(staff, Event.objects.get(), {person().pk: None})


# What the rest of Engage makes of it


def test_imported_history_counts_where_it_should(staff: User, campus: Organization) -> None:
    run(staff, "memberships", MEMBER, {**MEMBER, "person_source_id": "p-2"})
    run(staff, "attendance", CAME)

    now = timezone.now()
    totals = _campus_day_counts(now - timedelta(days=3650), now + timedelta(days=1))
    assert (totals["active_members"], totals["new_members"]) == (2, 0)
    assert (totals["events_held"], totals["rsvps"], totals["attendances"]) == (0, 0, 0)
    record = build_involvement_record(person())
    assert record["terms"] == []
    (source,) = record["imported"]
    assert source["source_label"] == "Old"
    assert [club["organization_name"] for club in source["clubs"]] == ["Chess Club"]
    assert [event["title"] for event in source["events"]] == ["Spring open"]


def test_someone_who_joins_again_in_engage_is_no_longer_imported_history(
    staff: User, campus: Organization
) -> None:
    left = {"joined_on": "2023-09-01", "left_on": "2024-05-01"}
    run(staff, "memberships", {**MEMBER, **left}, {**MEMBER, "person_source_id": "p-2"})

    request_membership(campus, person())

    now = timezone.now()
    totals = _campus_day_counts(now - timedelta(days=3650), now + timedelta(days=1))
    assert (totals["active_members"], totals["new_members"]) == (2, 1)
    record = build_involvement_record(person())
    assert record["imported"] == []
    ((club,),) = [term["clubs"] for term in record["terms"]]
    assert (club["organization_name"], club["joined_on"]) == ("Chess Club", timezone.localdate())
    assert build_involvement_record(person("sub-2"))["terms"] == []


@pytest.mark.django_db(transaction=True)
def test_nothing_reaches_people_or_other_systems(staff: User, campus: Organization) -> None:
    """Everything that could be told is in place, and an ordinary member shows that it works.

    Webhooks are queued after a commit, so this needs real transactions.
    """
    WebhookEndpoint.objects.create(
        name="Campus", url="https://hooks.example.edu/engage", events=list(WebhookEventType.values)
    )
    assert sent() == NOTHING

    run(staff, "memberships", OFFICER, {**MEMBER, "person_source_id": "p-2"})
    run(staff, "attendance", CAME, {**CAME, "person_source_id": "p-2"})
    run(staff, "memberships", MEMBER)
    run(staff, "attendance", CAME)

    assert sent() == NOTHING
    assert Membership.objects.count() == Attendance.objects.count() == 2

    create_membership_for_staff(staff, campus, User.objects.create_user(email="new@example.edu"))
    assert Job.objects.filter(kind=WEBHOOK_DELIVER_JOB).exists()


def test_club_news_reaches_members_who_use_engage_and_not_the_others(
    staff: User, campus: Organization
) -> None:
    run(staff, "memberships", MEMBER, {**MEMBER, "person_source_id": "p-2"})
    User.objects.filter(pk=person("sub-2").pk).update(unclaimed_since=None, email="tom@example.edu")

    post_announcement(staff, campus, title="Hello", body="Welcome.")
    now = timezone.now()
    event = create_event(
        staff,
        campus,
        title="Tonight",
        starts_at=now + timedelta(hours=1),
        ends_at=now + timedelta(hours=2),
    )
    publish_event(staff, event)
    run_pending_jobs()

    assert set(Notification.objects.values_list("user", flat=True)) == {person("sub-2").pk}
    assert Notification.objects.count() >= 2


_race_guarantee = pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="needs two connections at the same time, so PostgreSQL only",
)


def _applying(staff: User, batch: ImportBatch) -> dict[str, Any]:
    """Press "Apply" and return what the job is given."""
    start_apply(staff, batch)
    batch.refresh_from_db()
    return {"batch_id": str(batch.pk), "attempt": batch.attempt}


@_race_guarantee
@pytest.mark.django_db(transaction=True)
def test_two_apply_jobs_at_once_record_each_person_once(
    staff: User, campus: Organization, race: Callable[..., list[BaseException | None]]
) -> None:
    run(staff, "events", *({**EVENT, "source_id": f"e-{n}"} for n in range(10)))
    rows = [
        {"event_source_id": f"e-{n}", "person_source_id": f"p-{person_number}"}
        for n in range(10)
        for person_number in (1, 2)
    ]
    batch = check(staff, "attendance", *rows)
    payload = _applying(staff, batch)

    assert race(lambda: run_apply(payload), lambda: run_apply(payload)) == [None, None]

    batch.refresh_from_db()
    assert (batch.status, seen(batch)) == ("applied", {"create": 20})
    assert Attendance.objects.count() == 20


@_race_guarantee
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("delay", [0.0, 0.005, 0.01, 0.02, 0.04])
@pytest.mark.parametrize(("kind", "row"), [("memberships", OFFICER), ("attendance", CAME)])
def test_an_import_racing_an_erasure_leaves_the_person_out(
    staff: User,
    campus: Organization,
    race: Callable[..., list[BaseException | None]],
    kind: str,
    row: dict[str, str],
    delay: float,
) -> None:
    user = person()
    batch = check(staff, kind, row, {**row, "person_source_id": "p-2"})
    payload = _applying(staff, batch)

    def erase() -> None:
        time.sleep(delay)
        erase_user(user, requested_by=staff)

    assert race(lambda: run_apply(payload), erase) == [None, None]

    assert not Membership.objects.filter(user=user, state=Membership.State.ACTIVE).exists()
    assert not ImportedSeat.objects.filter(membership__user=user).exists()
    assert not ImportedPerson.objects.filter(source_id="p-1").exists()
    assert not batch.rows.filter(person_source_id="p-1").exists()
    assert batch.rows.get().action == "create"
