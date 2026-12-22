"""Importing clubs and past events, importing them again, and telling nobody."""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user
from engage.events.models import Event
from engage.events.services import create_event, import_past_event, publish_event
from engage.imports.models import ImportBatch, ImportedRecord, ImportRow
from engage.imports.services import apply_batch, create_batch, set_mapping
from engage.integrations.models import WebhookEndpoint, WebhookEventType
from engage.jobs.models import Job
from engage.jobs.services import run_pending_jobs
from engage.lti.models import AgsScoreJob
from engage.notifications.models import Notification, OutboundEmail
from engage.organizations.models import (
    Follow,
    Membership,
    Organization,
    OrganizationApplication,
)
from engage.organizations.services import create_organization, import_organization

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


def check(staff: User, kind: str, *rows: dict[str, str], source: str = "old") -> ImportBatch:
    """Upload rows and take them as far as staff can review them."""
    text = io.StringIO()
    names = list(dict.fromkeys(name for row in rows for name in row))
    writer = csv.DictWriter(text, names)
    writer.writeheader()
    writer.writerows(rows)
    batch = create_batch(
        staff,
        kind=kind,
        upload=SimpleUploadedFile("file.csv", text.getvalue().encode()),
        source_key=source,
        source_label=source.title(),
    )
    run_pending_jobs()
    batch.refresh_from_db()
    set_mapping(staff, batch, batch.mapping)
    run_pending_jobs()
    batch.refresh_from_db()
    assert batch.status == "validated", batch.error_message
    return batch


def apply(staff: User, batch: ImportBatch) -> ImportBatch:
    """Apply a checked import and return it finished."""
    apply_batch(staff, batch)
    run_pending_jobs()
    batch.refresh_from_db()
    assert batch.status == "applied", batch.error_message
    return batch


def run(staff: User, kind: str, *rows: dict[str, str], source: str = "old") -> ImportBatch:
    """Import rows. The check must have said what then happened."""
    batch = check(staff, kind, *rows, source=source)
    expected = batch.counts
    assert apply(staff, batch).counts == expected
    return batch


def outcome(batch: ImportBatch, number: int = 2) -> tuple[str, list[tuple[str, str]]]:
    """Return the action of a row, and the field and code of each entry on it."""
    row = batch.rows.get(row_number=number)
    return row.action, [(entry["field"], entry["code"]) for entry in row.errors]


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

    assert batch.counts == {"create": 0, "update": 0, "unchanged": 2, "skip": 0, "error": 0}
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


def test_an_edit_between_the_check_and_the_import_is_kept(staff: User) -> None:
    run(staff, "clubs", CLUB)
    batch = check(staff, "clubs", {**CLUB, "description": "From the file"})
    assert outcome(batch) == ("update", [])
    Organization.objects.update(description="From an officer")

    apply(staff, batch)

    assert outcome(batch) == ("unchanged", [("description", "kept")])
    assert Organization.objects.get().description == "From an officer"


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

    assert again.counts["unchanged"] == 1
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


def test_only_staff_can_call_the_import_services(staff: User) -> None:
    officer = User.objects.create_user(email="officer@example.edu")
    club = create_organization(staff, name="Chess", slug="chess")

    with pytest.raises(PermissionDenied):
        import_organization(officer, club, {"description": "x"})
    with pytest.raises(PermissionDenied):
        import_past_event(officer, club, None, {})


# Nobody is told


def _sent() -> dict[str, int]:
    """Count everything that leaves Engage or tells a person something."""
    return {
        "jobs": Job.objects.exclude(kind__startswith="imports.").count(),
        "notices": Notification.objects.count(),
        "emails": OutboundEmail.objects.count() + len(mail.outbox),
        "grades": AgsScoreJob.objects.count(),
    }


def test_an_import_sends_nothing_to_people_or_other_systems(staff: User) -> None:
    """Everything that could be told is in place, and an ordinary event shows that it works."""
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
    nothing = dict.fromkeys(("jobs", "notices", "emails", "grades"), 0)
    assert _sent() == nothing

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
    assert _sent() == nothing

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
    assert _sent()["jobs"] > 0
    assert _sent()["notices"] > 0


def test_rows_never_reach_the_review_with_a_value_that_was_not_mapped(staff: User) -> None:
    check(staff, "clubs", {**CLUB, "adviser_phone": "555 0100"})

    row: Any = ImportRow.objects.get()
    assert row.values == CLUB
