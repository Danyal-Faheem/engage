"""Importing clubs and past events, importing them again, and telling nobody."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user
from engage.events.models import Event
from engage.events.services import create_event, import_past_event, publish_event, update_event
from engage.imports.models import ImportedRecord, ImportRow
from engage.integrations.models import WebhookEndpoint, WebhookEventType
from engage.integrations.services import WEBHOOK_DELIVER_JOB
from engage.jobs.models import Job
from engage.jobs.services import run_pending_jobs
from engage.organizations.models import (
    Follow,
    Membership,
    Organization,
    OrganizationApplication,
)
from engage.organizations.services import create_organization, import_organization
from imports_support import NOTHING, apply, check, outcome, run, sent

CLUB = {"source_id": "c-1", "name": "Chess Club", "description": "We play."}
EVENT = {
    "source_id": "e-1",
    "club_source_id": "c-1",
    "title": "Spring open",
    "starts_at": "2024-04-01 18:00",
    "ends_at": "2024-04-01 20:00",
    "timezone": "America/New_York",
}


@pytest.fixture
def staff(db: None) -> User:
    """The staff member who runs the import."""
    return User.objects.create_user(email="imp-staff@example.edu", is_staff=True)


# Clubs


def test_a_club_is_created_with_what_the_file_says_and_defaults_for_the_rest(staff: User) -> None:
    batch = run(
        staff,
        "clubs",
        {
            "source_id": "c-1",
            "name": "Chess & Go Club",
            "slug": "",
            "category": "Academic",
            "description": "We play.",
            "membership_policy": "closed",
            "visibility": "unlisted",
            "status": "inactive",
            "contact_email": "chess@example.edu",
            "website_url": "https://chess.example.edu",
        },
        {"source_id": "c-2", "name": "Bridge", "slug": "Bridge-Players"},
    )

    club = Organization.objects.get(name="Chess & Go Club")
    assert (club.slug, club.category, club.description) == ("chess-go-club", "academic", "We play.")
    assert (club.membership_policy, club.visibility) == ("closed", "unlisted")
    assert (club.status, club.kind) == ("inactive", Organization.Kind.CLUB)
    assert (club.contact_email, club.website_url) == (
        "chess@example.edu",
        "https://chess.example.edu",
    )
    other = Organization.objects.get(slug="bridge-players")
    plain = create_organization(staff, name="Plain", slug="plain")
    assert (other.status, other.category) == (plain.status, plain.category)
    assert not Membership.objects.exists()
    assert batch.rows.get(row_number=2).target_ref == f"organizations.Organization:{club.pk}"
    assert "slug" not in ImportedRecord.objects.get(source_id="c-1").imported_values


def test_a_name_or_web_address_that_is_in_use_is_an_error_before_and_during_the_import(
    staff: User,
) -> None:
    create_organization(staff, name="Chess", slug="chess-players")
    OrganizationApplication.objects.create(
        submitted_by=staff,
        proposed_name="Go",
        proposed_slug="go-players",
        status=OrganizationApplication.Status.SUBMITTED,
    )
    batch = check(
        staff,
        "clubs",
        {"source_id": "1", "name": "CHESS", "slug": "a"},
        {"source_id": "2", "name": "b", "slug": "Chess-Players"},
        {"source_id": "3", "name": "go", "slug": "c"},
        {"source_id": "4", "name": "d", "slug": "go-players"},
        {"source_id": "5", "name": "Bridge", "slug": ""},
        {"source_id": "6", "name": "bridge", "slug": "e"},
        {"source_id": "7", "name": "Bridge!", "slug": ""},
        {"source_id": "8", "name": "囲碁部", "slug": ""},
        {"source_id": "9", "name": "Poker", "slug": ""},
        {"source_id": "9", "name": "Darts", "slug": ""},
    )

    assert [outcome(batch, number) for number in range(2, 12)] == [
        ("error", [("name", "taken")]),
        ("error", [("slug", "taken")]),
        ("error", [("name", "taken")]),
        ("error", [("slug", "taken")]),
        ("create", []),
        ("error", [("name", "taken")]),
        ("error", [("slug", "taken")]),
        ("error", [("slug", "required")]),
        ("create", []),
        ("error", [("source_id", "repeated")]),
    ]

    # Someone takes a name between the check and the import.
    create_organization(staff, name="Poker", slug="poker-night")
    apply(staff, batch)
    assert outcome(batch, 6) == ("create", [])
    assert outcome(batch, 10)[0] == "error"
    assert ImportedRecord.objects.count() == 1


def test_the_same_file_again_changes_nothing(staff: User) -> None:
    rows = [
        {**CLUB, "contact_email": "a@example.edu", "status": "inactive"},
        {"source_id": "c-2", "name": " Go ", "description": "Line one\nline two"},
    ]
    run(staff, "clubs", *rows)
    before = list(Organization.objects.order_by("pk").values())

    batch = run(staff, "clubs", *rows)

    assert batch.counts == {
        "create": 0,
        "update": 0,
        "unchanged": 2,
        "skip": 0,
        "error": 0,
        "officer_pending": 0,
        "remarks": 0,
        "written": 0,
    }
    assert list(Organization.objects.order_by("pk").values()) == before
    assert set(ImportedRecord.objects.values_list("last_batch", flat=True)) == {batch.pk}


def test_a_new_file_changes_only_what_nobody_edited_in_engage(staff: User) -> None:
    run(staff, "clubs", {**CLUB, "category": "academic", "website_url": "https://a.example.edu"})
    club = Organization.objects.get()
    club.name = "Chess Society"
    club.contact_email = "officer@example.edu"
    club.save()

    batch = run(
        staff,
        "clubs",
        {
            "source_id": "c-1",
            # The officer renamed the club, and the file has a third name.
            "name": "The Chess Club",
            # Changed in the file only.
            "description": "We play on Mondays.",
            # The same as before.
            "category": "academic",
            # An empty cell says nothing.
            "website_url": "",
            # Never imported before, and set by the officer.
            "contact_email": "old@example.edu",
            # Never imported before, and still the default.
            "visibility": "unlisted",
        },
    )

    assert outcome(batch) == ("update", [("name", "kept"), ("contact_email", "kept")])
    club.refresh_from_db()
    assert (club.name, club.contact_email) == ("Chess Society", "officer@example.edu")
    assert (club.description, club.visibility) == ("We play on Mondays.", "unlisted")
    assert club.website_url == "https://a.example.edu"
    # The next file compares with what was written, and not with what was left alone.
    assert ImportedRecord.objects.get().imported_values["name"] == "Chess Club"


def test_the_remark_about_a_made_up_web_address_blames_nobody(staff: User) -> None:
    run(staff, "clubs", {"source_id": "c-1", "name": "Chess Club"})

    batch = run(staff, "clubs", {"source_id": "c-1", "name": "Chess Club", "slug": "chess"})

    assert outcome(batch) == ("skip", [("slug", "kept")])
    assert batch.rows.get().errors[0]["message"] == (
        "Engage has a value here that did not come from a file, so the file does not change it."
    )
    assert Organization.objects.get().slug == "chess-club"


def test_an_edit_between_the_check_and_the_import_is_kept(staff: User) -> None:
    run(staff, "clubs", CLUB)
    batch = check(staff, "clubs", {**CLUB, "description": "From the file"})
    assert outcome(batch) == ("update", [])
    Organization.objects.update(description="From an officer")

    apply(staff, batch)

    assert outcome(batch) == ("skip", [("description", "kept")])
    assert Organization.objects.get().description == "From an officer"


def test_a_correction_is_imported_when_another_file_changed_nothing_meanwhile(staff: User) -> None:
    run(staff, "clubs", CLUB)
    same = check(staff, "clubs", CLUB)
    corrected = check(staff, "clubs", {**CLUB, "description": "We play every Tuesday."})

    apply(staff, same)
    apply(staff, corrected)

    assert (outcome(same), outcome(corrected)) == (("unchanged", []), ("update", []))
    assert Organization.objects.get().description == "We play every Tuesday."


def test_an_older_review_does_not_undo_a_newer_file(staff: User) -> None:
    run(staff, "clubs", CLUB)
    event = {**EVENT, "source_id": "e-7"}
    run(staff, "events", event)
    older = [
        check(staff, "clubs", CLUB),
        check(staff, "events", event),
        check(staff, "clubs", {**CLUB, "source_id": "c-2", "name": "Go", "slug": "go"}),
    ]
    assert [outcome(batch)[0] for batch in older] == ["unchanged", "unchanged", "create"]
    run(staff, "clubs", {**CLUB, "name": "Chess and Go"})
    run(staff, "events", {**event, "title": "The right title"})
    run(staff, "clubs", {**CLUB, "source_id": "c-2", "name": "Go Club", "slug": "go"})

    for batch in older:
        apply(staff, batch)
        assert outcome(batch) == ("skip", [("", "overtaken")])
        assert batch.counts["written"] == 0

    assert set(Organization.objects.values_list("name", flat=True)) == {"Chess and Go", "Go Club"}
    assert Event.objects.get().title == "The right title"
    # A file that is checked now can change them again.
    assert outcome(run(staff, "events", {**event, "title": "Another one"})) == ("update", [])


def test_a_club_deleted_in_engage_stays_deleted(staff: User) -> None:
    run(staff, "clubs", CLUB)
    Organization.objects.all().delete()

    batch = run(staff, "clubs", CLUB)

    assert outcome(batch) == ("skip", [("", "deleted")])
    assert not Organization.objects.exists()


def test_the_same_id_in_another_source_is_another_club(staff: User) -> None:
    run(staff, "clubs", CLUB)

    batch = run(staff, "clubs", {**CLUB, "name": "Other"}, source="other")

    assert outcome(batch) == ("create", [])
    assert Organization.objects.count() == 2


def test_an_erased_contact_address_stays_away_in_later_files(staff: User) -> None:
    person = User.objects.create_user(email="gone@example.edu")
    row = {**CLUB, "contact_email": "gone@example.edu"}
    run(staff, "clubs", row)
    waiting = check(staff, "clubs", {**row, "source_id": "c-2", "name": "Go"})

    erase_user(person, requested_by=staff)
    apply(staff, waiting)
    again = run(staff, "clubs", row)

    assert outcome(again) == ("skip", [("contact_email", "kept")])
    assert set(Organization.objects.values_list("contact_email", flat=True)) == {""}


# Past events


def test_a_past_event_is_published_history_without_a_check_in_code(staff: User) -> None:
    run(staff, "clubs", {**CLUB, "status": "inactive"})

    batch = run(staff, "events", {**EVENT, "location": "Hall 1", "category": "social"})

    event = Event.objects.get()
    assert outcome(batch) == ("create", [])
    assert (event.organization.name, event.title, event.creator) == (
        "Chess Club",
        "Spring open",
        staff,
    )
    assert event.starts_at == datetime(2024, 4, 1, 22, tzinfo=UTC)
    assert (event.timezone, event.location, event.category) == (
        "America/New_York",
        "Hall 1",
        "social",
    )
    assert (event.status, event.source) == (Event.Status.PUBLISHED, "imported")
    assert (event.checkin_pin, event.checkin_secret) == ("", "")
    assert not event.series_id


def test_an_event_keeps_the_time_zone_that_its_check_used(staff: User, settings: Any) -> None:
    """Staff reviewed the times in that zone, so a correction since then needs a new check."""
    settings.TIME_ZONE = "Asia/Dubai"
    run(staff, "clubs", CLUB)
    batch = check(staff, "events", EVENT, {**EVENT, "source_id": "e-2", "timezone": ""})
    zones = [row.values["timezone"] for row in batch.rows.order_by("row_number")]
    assert zones == ["America/New_York", "Asia/Dubai"]
    settings.TIME_ZONE = "UTC"

    apply(staff, batch)

    event = Event.objects.get(timezone="Asia/Dubai")
    assert event.starts_at == datetime(2024, 4, 1, 14, tzinfo=UTC)
    assert Event.objects.count() == 2


def test_event_rows_that_cannot_be_imported_say_why(staff: User) -> None:
    run(staff, "clubs", CLUB, {"source_id": "c-2", "name": "Gone"})
    Organization.objects.filter(name="Gone").delete()
    soon = timezone.now() + timedelta(hours=1)

    batch = run(
        staff,
        "events",
        {**EVENT, "club_source_id": "c-9"},
        {**EVENT, "source_id": "e-2", "club_source_id": "c-2"},
        {**EVENT, "source_id": "e-3", "ends_at": soon.isoformat()},
    )

    assert [outcome(batch, number) for number in (2, 3, 4)] == [
        ("error", [("club_source_id", "unknown")]),
        ("error", [("club_source_id", "deleted")]),
        ("error", [("ends_at", "upcoming")]),
    ]
    assert "Create upcoming events in Engage" in batch.rows.get(row_number=4).errors[0]["message"]
    assert not Event.objects.exists()


def test_the_event_service_refuses_an_upcoming_event_by_itself(staff: User) -> None:
    club = create_organization(staff, name="Chess", slug="chess")
    now = timezone.now()

    with pytest.raises(Exception, match="Create upcoming events in Engage"):
        import_past_event(
            staff,
            club,
            None,
            {"title": "Later", "starts_at": now, "ends_at": now + timedelta(hours=1)},
        )
    assert not Event.objects.exists()


def test_an_imported_event_can_move_within_the_past_only(staff: User) -> None:
    """Reports and feedback leave it out, so nothing that happens there from now on would count."""
    run(staff, "clubs", CLUB)
    run(staff, "events", EVENT)
    event, club = Event.objects.get(), Organization.objects.get()
    officer = User.objects.create_user(email="officer@example.edu")
    Membership.objects.create(organization=club, user=officer, role="officer", state="active")
    now = timezone.now()

    for ends_at in (now + timedelta(days=7), now + timedelta(minutes=5)):
        with pytest.raises(ValidationError, match="Create a new event"):
            update_event(officer, event, starts_at=now - timedelta(hours=1), ends_at=ends_at)
    moved = update_event(
        officer, event, starts_at=now - timedelta(hours=3), ends_at=now - timedelta(hours=1)
    )

    assert moved.starts_at == now - timedelta(hours=3)
    assert update_event(officer, event, title="Renamed").title == "Renamed"


def test_importing_events_again_changes_only_what_nobody_edited(staff: User) -> None:
    run(staff, "clubs", CLUB, {"source_id": "c-2", "name": "Go"})
    run(staff, "events", EVENT, {**EVENT, "source_id": "e-2"})
    first = Event.objects.get(
        pk=ImportedRecord.objects.get(kind="events", source_id="e-1").target_pk
    )
    calendar_sequence = first.calendar_sequence
    before = list(Event.objects.order_by("pk").values())

    same = run(staff, "events", EVENT, {**EVENT, "source_id": "e-2"})
    assert same.counts["unchanged"] == 2
    assert list(Event.objects.order_by("pk").values()) == before

    Event.objects.filter(pk=first.pk).update(title="Edited here")
    batch = run(
        staff,
        "events",
        {**EVENT, "title": "From the file", "ends_at": "2024-04-01 21:00"},
        {**EVENT, "source_id": "e-2", "club_source_id": "c-2"},
    )

    assert outcome(batch) == ("update", [("title", "kept")])
    assert outcome(batch, 3) == ("error", [("club_source_id", "changed")])
    first.refresh_from_db()
    assert first.title == "Edited here"
    assert first.ends_at == datetime(2024, 4, 2, 1, tzinfo=UTC)
    assert first.calendar_sequence == calendar_sequence + 1


@pytest.mark.parametrize(
    "edit",
    [
        {"starts_at": datetime(2024, 4, 1, 22, 30, tzinfo=UTC)},
        {"ends_at": datetime(2024, 4, 1, 23, tzinfo=UTC)},
        {"timezone": "America/Chicago"},
    ],
)
def test_start_end_and_time_zone_of_an_edited_event_change_together_or_not_at_all(
    staff: User, edit: dict[str, Any]
) -> None:
    """One new time beside two old ones can put an event hours away, or make it days long."""
    run(staff, "clubs", CLUB)
    run(staff, "events", EVENT)
    update_event(staff, Event.objects.get(), **edit)
    schedule = Event.objects.values_list("starts_at", "ends_at", "timezone")
    edited = schedule.get()
    # The file has the same times as before, so there is nothing to say.
    assert outcome(run(staff, "events", EVENT)) == ("unchanged", [])

    moved = {**EVENT, "timezone": "Asia/Karachi", "title": "New title"}
    batch = run(staff, "events", moved)

    assert outcome(batch) == ("update", [("", "kept")])
    assert "start, the end or the time zone" in batch.rows.get().errors[0]["message"]
    assert schedule.get() == edited
    assert Event.objects.get().title == "New title"


def test_a_remark_about_a_cell_stays_after_an_event_was_updated(staff: User) -> None:
    run(staff, "clubs", CLUB)
    event = {**EVENT, "starts_at": "2024-04-01 00:00:00"}
    run(staff, "events", event)
    Event.objects.update(location="Edited here")
    batch = check(staff, "events", {**event, "title": "New title", "location": "Hall 1"})
    remarks = ("update", [("starts_at", "midnight"), ("location", "kept")])
    assert outcome(batch) == remarks

    apply(staff, batch)

    assert outcome(batch) == remarks


def test_only_staff_can_call_the_import_services(staff: User) -> None:
    officer = User.objects.create_user(email="officer@example.edu")
    club = create_organization(staff, name="Chess", slug="chess")

    with pytest.raises(PermissionDenied):
        import_organization(officer, club, {"description": "x"})
    with pytest.raises(PermissionDenied):
        import_past_event(officer, club, None, {})


# Nobody is told


@pytest.mark.django_db(transaction=True)
def test_an_import_sends_nothing_to_people_or_other_systems(staff: User) -> None:
    """Everything that could be told is in place, and an ordinary event shows that it works.

    Webhooks are queued after a commit, so this needs real transactions.
    """
    WebhookEndpoint.objects.create(
        name="Campus", url="https://hooks.example.edu/engage", events=list(WebhookEventType.values)
    )
    run(staff, "clubs", {**CLUB, "visibility": "listed"})
    club = Organization.objects.get()
    for number in range(2):
        member = User.objects.create_user(email=f"member{number}@example.edu")
        Membership.objects.create(
            user=member, organization=club, state=Membership.State.ACTIVE, role="officer"
        )
        follower = User.objects.create_user(email=f"follower{number}@example.edu")
        Follow.objects.create(user=follower, organization=club)
    assert sent() == NOTHING

    run(
        staff,
        "clubs",
        {**CLUB, "name": "Chess Society", "status": "inactive"},
        {"source_id": "c-2", "name": "Go"},
    )
    recent = timezone.now() - timedelta(hours=1)
    run(staff, "events", {**EVENT, "ends_at": recent.isoformat()}, {**EVENT, "source_id": "e-2"})
    run(staff, "events", {**EVENT, "title": "New title", "starts_at": "2024-04-01 19:00"})
    assert Event.objects.filter(title="New title").exists()
    assert sent() == NOTHING

    club.refresh_from_db()
    club.status = Organization.Status.ACTIVE
    club.save()
    now = timezone.now()
    event = create_event(
        staff,
        club,
        title="Tonight",
        starts_at=now + timedelta(hours=1),
        ends_at=now + timedelta(hours=2),
    )
    publish_event(staff, event)
    run_pending_jobs()
    assert Job.objects.filter(kind=WEBHOOK_DELIVER_JOB).exists()
    assert sent()["notices"] > 0


def test_rows_never_reach_the_review_with_a_value_that_was_not_mapped(staff: User) -> None:
    check(staff, "clubs", {**CLUB, "adviser_phone": "555 0100"})

    row: Any = ImportRow.objects.get()
    assert row.values == CLUB
