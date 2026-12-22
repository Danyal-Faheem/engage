"""The template files in the docs work as they are, twice, and reach nobody."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from engage.accounts.models import User
from engage.events.models import Attendance, Event
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider, ProviderAccount
from engage.identity.services import resolve_provider_user
from engage.imports.kinds import KINDS
from engage.imports.models import ImportBatch
from engage.imports.rows import import_fields
from engage.imports.services import create_batch, set_mapping
from engage.integrations.models import WebhookEndpoint, WebhookEventType
from engage.jobs.services import run_pending_jobs
from engage.organizations.models import Membership, Organization
from imports_support import NOTHING, sent, start_apply

TEMPLATES = Path(__file__).resolve().parents[2] / "docs" / "import" / "templates"


@pytest.fixture
def staff(db: None) -> User:
    """The staff member who runs the import."""
    return User.objects.create_user(email="imp-staff@example.edu", is_staff=True)


@pytest.fixture
def provider(db: None) -> LoginProvider:
    """The sign-in that the people in a file use."""
    return LoginProvider.objects.create(kind="saml", name="Campus login")


def _run(staff: User, kind: str, provider: LoginProvider) -> dict[str, int]:
    """Import a template the way staff do, with the suggested columns, and return the counts."""
    batch = create_batch(
        staff,
        kind=kind,
        upload=SimpleUploadedFile(f"{kind}.csv", (TEMPLATES / f"{kind}.csv").read_bytes()),
        source_key="old",
        source_label="Old system",
        login_provider=provider if kind == "people" else None,
    )
    run_pending_jobs()
    batch.refresh_from_db()
    set_mapping(staff, batch, batch.mapping)
    run_pending_jobs()
    start_apply(staff, ImportBatch.objects.get(pk=batch.pk))
    run_pending_jobs()
    batch.refresh_from_db()
    assert (batch.status, batch.error_message) == ("applied", "")
    problems = {row.row_number: row.errors for row in batch.rows.filter(action="error")}
    assert not problems, (kind, problems)
    return batch.counts


@pytest.mark.parametrize("kind", list(KINDS))
def test_a_template_has_every_column_of_its_kind(kind: str) -> None:
    with (TEMPLATES / f"{kind}.csv").open(encoding="utf-8", newline="") as file:
        header, *rows = csv.reader(file)

    assert header == list(import_fields(kind))
    assert rows


# Webhooks are queued after a commit, so this needs real transactions.
@pytest.mark.django_db(transaction=True)
def test_every_template_is_imported_once_and_changes_nothing_the_second_time(
    staff: User, provider: LoginProvider
) -> None:
    WebhookEndpoint.objects.create(
        name="Campus", url="https://hooks.example.edu/engage", events=list(WebhookEventType.values)
    )
    order = ("clubs", "people", "memberships", "events", "attendance")
    first = {kind: _run(staff, kind, provider) for kind in order}
    again = {kind: _run(staff, kind, provider) for kind in order}

    assert {kind: counts["create"] for kind, counts in first.items()} == {
        "clubs": 3,
        "people": 4,
        "memberships": 5,
        "events": 3,
        "attendance": 6,
    }
    for kind, counts in again.items():
        assert (counts["create"], counts["update"]) == (0, 0), kind
        assert counts["unchanged"] == first[kind]["create"], kind

    people = User.objects.exclude(pk=staff.pk)
    assert people.count() == 4
    for person in people:
        assert person.email is None
        assert not (person.is_staff or person.is_superuser or person.has_usable_password())
    members = Membership.objects.filter(state=Membership.State.ACTIVE)
    assert members.count() == 4
    assert not members.exclude(role=Membership.Role.MEMBER).exists()
    assert not Membership.objects.filter(organization__kind=Organization.Kind.COURSE_SPACE).exists()
    assert (Event.objects.count(), Attendance.objects.count()) == (3, 6)
    assert sent() == NOTHING


def test_a_person_from_the_template_finds_their_clubs_name_and_address(
    staff: User, provider: LoginProvider
) -> None:
    for kind in ("clubs", "people", "memberships"):
        _run(staff, kind, provider)
    account = ProviderAccount.objects.get(user__display_name="Ben Castillo")
    profile = Profile(
        external_user_id=account.external_user_id,
        username="ben",
        email="b.castillo@example.edu",
        name="Benjamín Castillo",
    )

    user = resolve_provider_user(provider, profile)

    assert user == account.user
    assert (user.display_name, user.email) == ("Benjamín Castillo", "b.castillo@example.edu")
    clubs = Membership.objects.filter(user=user, state=Membership.State.ACTIVE)
    assert set(clubs.values_list("organization__slug", flat=True)) == {
        "chess-club",
        "robotics-society",
    }
