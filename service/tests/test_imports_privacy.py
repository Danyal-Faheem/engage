"""Import data in the personal data export and in account erasure."""

from __future__ import annotations

from typing import Any

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.identity.models import LoginProvider, ProviderAccount
from engage.imports.models import (
    ImportBatch,
    ImportedPerson,
    ImportedRecord,
    ImportedSeat,
    ImportKind,
    ImportRow,
)
from engage.lti.models import LTIIdentity, LTIRegistration
from engage.organizations.models import Membership, Organization
from engage.organizations.services import create_organization


@pytest.fixture
def staff(db: None) -> User:
    """The staff member who uploads files."""
    return User.objects.create_user(email="imp-staff@example.edu", is_staff=True)


@pytest.fixture
def provider(db: None) -> LoginProvider:
    """The campus sign-in that people files name."""
    return LoginProvider.objects.create(
        kind="moodle", name="Moodle", base_url="https://lms.example.edu", client_id="cid"
    )


def _batch(staff: User, kind: str, source: str = "oldclubs", **extra: Any) -> ImportBatch:
    """Create a batch directly, so a test controls its rows."""
    return ImportBatch.objects.create(
        kind=kind,
        source_key=source,
        source_label=source.title(),
        original_filename="file.csv",
        file_format="csv",
        file_sha256="0" * 64,
        created_by=staff,
        **extra,
    )


def _row(batch: ImportBatch, number: int, person: str = "", **values: str) -> ImportRow:
    """Create one review row."""
    return ImportRow.objects.create(
        batch=batch,
        row_number=number,
        person_source_id=person,
        values=values,
        action=ImportRow.Action.CREATE,
    )


def test_only_a_people_batch_names_one_sign_in(staff: User, provider: LoginProvider) -> None:
    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="tool",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    _batch(staff, ImportKind.PEOPLE, login_provider=provider)
    for bad in (
        {"kind": ImportKind.PEOPLE},
        {
            "kind": ImportKind.PEOPLE,
            "login_provider": provider,
            "lti_registration": registration,
        },
        {"kind": ImportKind.CLUBS, "login_provider": provider},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            _batch(staff, **bad)


def test_import_data_about_a_person_is_exported_and_erased(
    staff: User, provider: LoginProvider
) -> None:
    person = User.objects.create_user(email="imp-ada@example.edu", display_name="Ada")
    ProviderAccount.objects.create(user=person, provider=provider, external_user_id="ada-1")
    people = _batch(staff, ImportKind.PEOPLE, login_provider=provider)
    ImportedPerson.objects.create(
        source_key="oldclubs",
        source_id="s-1",
        login_provider=provider,
        subject="ada-1",
        last_imported_at=timezone.now(),
    )
    _row(people, 2, "s-1", source_id="s-1", subject="ada-1", display_name="Ada")
    other = _row(people, 3, "s-2", source_id="s-2", subject="bob-1", display_name="Bob")
    memberships = _batch(staff, ImportKind.MEMBERSHIPS)
    _row(memberships, 2, "s-1", club_source_id="c-1")
    same_id_elsewhere = _row(
        _batch(staff, ImportKind.MEMBERSHIPS, source="another"), 2, "s-1", club_source_id="c-1"
    )
    club = create_organization(staff, slug="imp-club", name="Import Club")
    membership = Membership.objects.create(
        organization=club, user=person, state=Membership.State.ACTIVE
    )
    ImportedSeat.objects.create(membership=membership, officer_title="President")

    exported = export_user_data(person)["imported_data"]
    assert [row["kind"] for row in exported["rows"]] == ["people", "memberships"]
    assert exported["rows"][0]["values"]["display_name"] == "Ada"
    assert exported["people"][0]["subject"] == "ada-1"
    assert exported["officer_seats"][0]["officer_title"] == "President"

    erase_user(person)

    assert set(ImportRow.objects.values_list("pk", flat=True)) == {other.pk, same_id_elsewhere.pk}
    assert not ImportedPerson.objects.exists()
    assert not ImportedSeat.objects.exists()


def test_a_people_row_that_was_never_applied_is_erased_by_its_sign_in_id(staff: User) -> None:
    """The import map has no entry yet, and other files name the person by source id only."""
    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="tool",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    person = User.objects.create_user(email=None, display_name="Lin")
    LTIIdentity.objects.create(user=person, registration=registration, subject="lin-sub")
    _row(
        _batch(staff, ImportKind.PEOPLE, lti_registration=registration),
        2,
        "s-9",
        source_id="s-9",
        subject="lin-sub",
    )
    _row(_batch(staff, ImportKind.ATTENDANCE), 2, "s-9", event_source_id="e-1")

    erase_user(person)

    assert not ImportRow.objects.exists()


def test_an_erased_contact_address_cannot_come_back_from_an_import(staff: User) -> None:
    person = User.objects.create_user(email="imp-contact@example.edu")
    club = create_organization(staff, slug="imp-contact", name="Contact Club")
    Organization.objects.filter(pk=club.pk).update(contact_email="imp-contact@example.edu")
    batch = _batch(staff, ImportKind.CLUBS)
    record = ImportedRecord.objects.create(
        source_key="oldclubs",
        kind=ImportKind.CLUBS,
        source_id="c-1",
        target_model="organizations.Organization",
        target_pk=str(club.pk),
        imported_values={"name": "Contact Club", "contact_email": "Imp-Contact@example.edu"},
    )
    waiting = _row(batch, 2, source_id="c-1", contact_email="imp-contact@example.edu")

    erase_user(person)

    record.refresh_from_db()
    waiting.refresh_from_db()
    # Null, not empty: an empty value would equal the club's own and look unchanged by officers.
    assert record.imported_values == {"name": "Contact Club", "contact_email": None}
    assert waiting.values == {"source_id": "c-1", "contact_email": None}
