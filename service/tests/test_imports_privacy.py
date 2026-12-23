"""Import data in the personal data export and in account erasure."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.models import QuerySet
from django.test import Client
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import erase_user, export_user_data
from engage.audit.models import AuditEvent
from engage.audit.services import record
from engage.events.models import Attendance, Event, RecordSource, Registration
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider, ProviderAccount
from engage.identity.services import create_imported_account, resolve_provider_user
from engage.imports import jobs
from engage.imports.erased import ErasedPersonError, keep_out, lti_key, provider_key
from engage.imports.jobs import run_apply
from engage.imports.models import (
    ErasedImportKey,
    ImportBatch,
    ImportedPerson,
    ImportedRecord,
    ImportedSeat,
    ImportKind,
    ImportRow,
)
from engage.imports.services import locked_batch, set_mapping
from engage.jobs.services import run_pending_jobs
from engage.lti.models import LTIIdentity, LTIRegistration
from engage.lti.services import approve_registration
from engage.organizations.models import Membership, Organization
from engage.organizations.services import create_organization
from imports_support import apply, check, run, start_apply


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


def test_the_export_does_not_call_an_imported_check_in_the_persons_own(staff: User) -> None:
    person = User.objects.create_user(email="imp-ada@example.edu")
    starts_at = timezone.now() - timedelta(days=9)
    event = Event.objects.create(
        organization=create_organization(staff, slug="imp-club", name="Import Club"),
        title="Film night",
        creator=staff,
        starts_at=starts_at,
        ends_at=starts_at + timedelta(hours=1),
        source=RecordSource.IMPORTED,
    )
    attendance = Attendance.objects.create(
        registration=Registration.objects.create(event=event, user=person),
        source=RecordSource.IMPORTED,
        checked_in_at=starts_at,
        time_is_assumed=True,
    )

    def exported() -> tuple[str, bool]:
        """Return how the export describes the only check-in."""
        (row,) = export_user_data(person)["attendances"]
        return row["method"], row["time_is_assumed"]

    assert exported() == ("imported", True)
    Attendance.objects.filter(pk=attendance.pk).update(checked_in_by=staff, time_is_assumed=False)
    assert exported() == ("manager_override", False)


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


# Two people rows with one source id. Alice is s1 and Bob is s2.


ALICE = {"source_id": "P1", "subject": "s1", "display_name": "Alice", "email_hint": "a@example.edu"}
BOB = {"source_id": "P1", "subject": "s2", "display_name": "Bob", "email_hint": "b@example.edu"}


def _sign_in(provider: LoginProvider, subject: str) -> User:
    profile = Profile(external_user_id=subject, username=subject, email=None, name=subject)
    return resolve_provider_user(provider, profile)


def _exported_rows(user: User) -> list[tuple[str, str | None]]:
    """Return the kind and the sign-in ID of each row in a person's export."""
    rows = export_user_data(user)["imported_data"]["rows"]
    return [(row["kind"], row["values"].get("subject")) for row in rows]


def _kept_rows() -> list[tuple[str, str | None]]:
    """Return the kind and the sign-in ID of each row that is stored."""
    rows = ImportRow.objects.select_related("batch").order_by("batch__created_at", "row_number")
    return [(row.batch.kind, row.values.get("subject")) for row in rows]


@pytest.mark.parametrize("one_file", [True, False])
def test_people_rows_with_one_source_id_belong_to_the_person_who_signs_in(
    staff: User, provider: LoginProvider, one_file: bool
) -> None:
    """In one file the second row is an error. In two waiting files neither is."""
    if one_file:
        check(staff, "people", ALICE, BOB, login_provider=provider)
    else:
        for row in (ALICE, BOB):
            waiting = check(staff, "people", row, login_provider=provider)
            assert waiting.counts["error"] == 0
    run(staff, "clubs", {"source_id": "C1", "name": "Chess"})
    check(staff, "memberships", {"club_source_id": "C1", "person_source_id": "P1"})
    alice, bob = _sign_in(provider, "s1"), _sign_in(provider, "s2")

    # Nobody can tell whose membership it is, so nobody gets it.
    assert _exported_rows(alice) == [("people", "s1")]
    assert _exported_rows(bob) == [("people", "s2")]

    erase_user(bob)

    assert _kept_rows() == [("people", "s1"), ("clubs", None), ("memberships", None)]
    # Bob's row is gone, so the source id is Alice's alone now.
    assert _exported_rows(alice) == [("people", "s1"), ("memberships", None)]


def test_a_later_row_with_the_source_id_of_a_known_person_takes_nothing_from_them(
    staff: User, provider: LoginProvider
) -> None:
    run(staff, "clubs", {"source_id": "C1", "name": "Chess"})
    run(staff, "people", ALICE, login_provider=provider)
    waiting = check(staff, "memberships", {"club_source_id": "C1", "person_source_id": "P1"})
    refused = check(staff, "people", BOB, login_provider=provider)
    assert refused.counts["error"] == 1
    alice, bob = _sign_in(provider, "s1"), _sign_in(provider, "s2")

    assert _exported_rows(bob) == [("people", "s2")]
    assert _exported_rows(alice) == [("people", "s1"), ("memberships", None)]

    erase_user(bob)

    assert ImportedPerson.objects.get().subject == "s1"
    apply(staff, waiting)
    assert Membership.objects.get(origin="imported").user == alice


def test_the_erasure_of_a_known_person_leaves_the_row_of_someone_else(
    staff: User, provider: LoginProvider
) -> None:
    run(staff, "people", ALICE, login_provider=provider)
    check(staff, "people", BOB, login_provider=provider)
    check(staff, "memberships", {"club_source_id": "C1", "person_source_id": "P1"})

    erase_user(_sign_in(provider, "s1"))

    assert _kept_rows() == [("people", "s2")]


def test_a_sign_in_id_of_another_provider_is_another_person(
    staff: User, provider: LoginProvider
) -> None:
    other = LoginProvider.objects.create(kind="saml", name="Other")
    check(staff, "people", ALICE, login_provider=provider)
    check(staff, "people", {**BOB, "subject": "s1"}, login_provider=other)
    check(staff, "attendance", {"event_source_id": "E1", "person_source_id": "P1"})

    alice = _sign_in(provider, "s1")
    assert len(_exported_rows(alice)) == 1
    erase_user(alice)

    assert _kept_rows() == [("people", "s1"), ("attendance", None)]
    assert ImportRow.objects.filter(batch__login_provider=other).exists()


def test_a_person_gets_and_deletes_only_their_own_rows_themselves(
    staff: User, provider: LoginProvider, client: Client
) -> None:
    check(staff, "people", ALICE, BOB, login_provider=provider)
    client.force_login(_sign_in(provider, "s2"))

    exported = client.get("/api/v1/me/export/").json()["imported_data"]["rows"]
    assert [row["values"]["email_hint"] for row in exported] == ["b@example.edu"]
    client.post("/api/v1/me/delete/", {"confirmation": "DELETE"}, content_type="application/json")

    assert User.objects.filter(deleted_at__isnull=False).count() == 1
    assert _kept_rows() == [("people", "s1")]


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


# People who were erased


ROW = {"source_id": "p-1", "subject": "sub-1", "display_name": "KHAN S"}
SARA = Profile(external_user_id="sub-1", username="sara", email="sara@example.edu", name="Sara K")


@pytest.fixture
def registration(db: None) -> LTIRegistration:
    """An LTI platform that sends people by its own identifiers."""
    return _registration("first")


def _registration(client_id: str, **extra: Any) -> LTIRegistration:
    """Register the campus LMS, which can be done more than once."""
    return LTIRegistration.objects.create(
        issuer="https://moodle.example.edu",
        client_id=client_id,
        auth_login_url="https://moodle.example.edu/auth",
        auth_token_url="https://moodle.example.edu/token",
        platform_jwks_url="https://moodle.example.edu/certs",
        **extra,
    )


def _refused(batch: ImportBatch) -> bool:
    """Check that the only row is refused without a reason, and that nothing of it is kept."""
    row = batch.rows.get()
    assert (row.values, row.source_id, row.person_source_id) == ({}, "", "")
    assert [(entry["code"], entry["message"]) for entry in row.errors] == [
        ("refused", "This person can't be imported.")
    ]
    return row.action == ImportRow.Action.ERROR


@pytest.mark.parametrize("was_imported", [True, False])
@pytest.mark.parametrize("sign_in", ["login_provider", "lti_registration"])
def test_an_erased_person_does_not_come_back_with_the_next_file(
    staff: User,
    provider: LoginProvider,
    registration: LTIRegistration,
    sign_in: str,
    was_imported: bool,
) -> None:
    binding = {sign_in: provider if sign_in == "login_provider" else registration}
    if was_imported:
        run(staff, "people", ROW, **binding)
    elif sign_in == "login_provider":
        resolve_provider_user(provider, SARA)
    else:
        LTIIdentity.objects.create(
            registration=registration, subject="sub-1", user=User.objects.create_user()
        )
    erase_user(User.objects.exclude(pk=staff.pk).get())

    batch = run(staff, "people", ROW, {**ROW, "source_id": "p-2", "subject": "sub-2"}, **binding)

    assert (batch.counts["error"], batch.counts["create"]) == (1, 1)
    batch.rows.filter(row_number=3).delete()
    assert _refused(batch)
    assert list(ImportedPerson.objects.values_list("subject", flat=True)) == ["sub-2"]
    assert User.objects.filter(deleted_at=None).exclude(pk=staff.pk).count() == 1


def test_no_row_about_an_erased_person_is_kept_whatever_else_is_wrong_with_it(
    staff: User, provider: LoginProvider
) -> None:
    erase_user(resolve_provider_user(provider, SARA))
    hint = {"email_hint": "sara@example.edu"}

    batch = check(
        staff,
        "people",
        {**ROW, **hint},
        {**ROW, **hint},
        {**ROW, **hint, "display_name": ""},
        {**ROW, "source_id": "p-2", "subject": "sub-2", "display_name": ""},
        login_provider=provider,
    )

    rows = {row.row_number: (row.source_id, bool(row.values)) for row in batch.rows.all()}
    assert rows == {2: ("", False), 3: ("", False), 4: ("", False), 5: ("p-2", True)}
    assert batch.counts["error"] == 4


def test_an_erased_person_can_sign_in_again_and_later_files_work_for_them(
    staff: User, provider: LoginProvider
) -> None:
    erase_user(resolve_provider_user(provider, SARA))

    back = resolve_provider_user(provider, SARA)
    batch = run(staff, "people", ROW, login_provider=provider)

    assert batch.counts["unchanged"] == 1
    assert ImportedPerson.objects.get().subject == "sub-1"
    back.refresh_from_db()
    assert (back.display_name, back.unclaimed_since) == ("Sara K", None)
    assert len(export_user_data(back)["imported_data"]["erased_before"]) == 1
    assert export_user_data(staff)["imported_data"]["erased_before"] == []

    erase_user(back)
    assert _refused(run(staff, "people", ROW, login_provider=provider))


def test_an_erasure_between_the_check_and_the_import_is_respected(
    staff: User, provider: LoginProvider
) -> None:
    """The list is read again for each row, not only when the file is checked."""
    batch = check(staff, "people", ROW, login_provider=provider)
    assert batch.counts["create"] == 1
    keep_out([provider_key(provider.pk, "sub-1")])

    apply(staff, batch)

    assert _refused(batch)
    assert not ProviderAccount.objects.exists()
    assert User.objects.get() == staff


def test_an_erasure_during_the_check_is_respected(
    staff: User, provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The erasure finds no rows yet, and the check has already read the list."""
    user = resolve_provider_user(provider, SARA)
    checked_rows = jobs._checked_rows

    def erase_after(batch: ImportBatch, sheet: Any) -> list[ImportRow]:
        rows = checked_rows(batch, sheet)
        erase_user(user)
        return rows

    monkeypatch.setattr(jobs, "_checked_rows", erase_after)
    batch = check(staff, "people", ROW, login_provider=provider)

    assert _refused(batch)
    assert batch.counts["error"] == 1


def test_the_list_holds_a_keyed_hash_that_is_different_for_each_sign_in(
    staff: User, provider: LoginProvider, registration: LTIRegistration, settings: Any
) -> None:
    other = LoginProvider.objects.create(kind="saml", name="Other")
    keys = [
        provider_key(provider.pk, "sub-1"),
        provider_key(other.pk, "sub-1"),
        lti_key(registration.issuer, "sub-1"),
        lti_key(registration.issuer, "sub-2"),
    ]
    settings.SECRET_KEY = "another-secret"
    keys.append(provider_key(provider.pk, "sub-1"))

    assert len({*keys}) == 5
    assert all(len(key) == 64 for key in keys)
    assert lti_key("https://Moodle.example.edu/", "sub-1") == lti_key(registration.issuer, "sub-1")


def test_an_erasure_that_nobody_asked_for_leaves_no_key(
    staff: User, provider: LoginProvider
) -> None:
    run(staff, "people", ROW, login_provider=provider)

    erase_user(ProviderAccount.objects.get().user, block_reimport=False)

    assert not ErasedImportKey.objects.exists()
    assert run(staff, "people", ROW, login_provider=provider).counts["create"] == 1


def test_a_platform_that_is_registered_again_keeps_its_imported_people(
    staff: User, registration: LTIRegistration
) -> None:
    run(staff, "clubs", {"source_id": "c-1", "name": "Chess"})
    gone = {**ROW, "source_id": "p-2", "subject": "sub-2"}
    run(staff, "people", ROW, gone, lti_registration=registration)
    erase_user(LTIIdentity.objects.get(subject="sub-2").user)
    waiting = check(staff, "people", ROW, lti_registration=registration)
    new = _registration("second", enabled=False)

    assert approve_registration(new, approved_by=staff, supersede_same_issuer=True)

    assert apply(staff, waiting).counts["unchanged"] == 1
    person = ImportedPerson.objects.get()
    user = LTIIdentity.objects.get().user
    assert (person.lti_registration, LTIIdentity.objects.get().registration) == (new, new)
    joined = {"club_source_id": "c-1", "person_source_id": "p-1"}
    assert run(staff, "memberships", joined).counts["create"] == 1
    assert Membership.objects.get().user == user
    assert _refused(run(staff, "people", gone, lti_registration=new))

    erase_user(user)
    assert not ImportedPerson.objects.exists()
    assert not ImportRow.objects.exclude(values={}).filter(batch__kind="people").exists()


def test_a_person_who_is_at_both_registrations_does_not_stop_the_approval(
    staff: User, registration: LTIRegistration
) -> None:
    run(staff, "people", ROW, lti_registration=registration)
    new = _registration("second")
    run(staff, "people", {**ROW, "source_id": "p-9"}, lti_registration=new)
    new.enabled = False
    new.save()

    assert approve_registration(new, approved_by=staff, supersede_same_issuer=True)

    assert dict(ImportedPerson.objects.values_list("source_id", "lti_registration")) == {
        "p-1": registration.pk,
        "p-9": new.pk,
    }


_race_guarantee = pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="needs two connections at the same time, so PostgreSQL only",
)


@_race_guarantee
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("delay", [0.0, 0.003, 0.006, 0.01, 0.015, 0.02, 0.03])
@pytest.mark.parametrize("starts_first", ["import", "erasure"])
def test_an_import_racing_an_erasure_of_the_same_person_never_brings_them_back(
    staff: User,
    provider: LoginProvider,
    race: Callable[..., list[BaseException | None]],
    delay: float,
    starts_first: str,
) -> None:
    user = resolve_provider_user(provider, SARA)
    batch = start_apply(staff, check(staff, "people", ROW, login_provider=provider))
    payload = {"batch_id": str(batch.pk), "attempt": batch.attempt}

    def erase() -> None:
        time.sleep(delay if starts_first == "import" else 0)
        erase_user(user, requested_by=staff)

    def run_import() -> None:
        time.sleep(delay if starts_first == "erasure" else 0)
        run_apply(payload)

    assert race(run_import, erase) == [None, None]

    assert not ProviderAccount.objects.exists()
    assert not ImportedPerson.objects.exists()
    assert not batch.rows.exclude(values={}).exists()
    assert not User.objects.filter(display_name="KHAN S").exists()


@_race_guarantee
@pytest.mark.django_db(transaction=True)
def test_an_import_waits_for_an_erasure_that_is_still_running_before_it_reads_the_list(
    provider: LoginProvider,
    race: Callable[..., list[BaseException | None]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The import looked for the account before the person had one, so it has nobody to wait for."""
    user = resolve_provider_user(provider, SARA)
    monkeypatch.setattr("engage.identity.services._locked_owner", lambda identities: None)
    erased = threading.Event()

    @transaction.atomic
    def erase() -> None:
        erase_user(user)
        erased.set()
        time.sleep(0.3)

    def import_them() -> None:
        assert erased.wait(5)
        create_imported_account(display_name="KHAN S", subject="sub-1", provider=provider)

    _, refused = race(erase, import_them)

    assert isinstance(refused, ErasedPersonError)
    assert User.objects.get().deleted_at is not None


@_race_guarantee
@pytest.mark.django_db(transaction=True)
def test_a_check_waits_for_an_erasure_that_is_still_running(
    staff: User,
    provider: LoginProvider,
    race: Callable[..., list[BaseException | None]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The erasure has deleted the rows it found, and nobody can see its key yet."""
    user = resolve_provider_user(provider, SARA)
    batch = check(staff, "people", ROW, login_provider=provider)
    set_mapping(staff, batch, batch.mapping)
    checked_rows = jobs._checked_rows
    checked, at_the_end = threading.Event(), threading.Event()

    def wait_after(batch: ImportBatch, sheet: Any) -> list[ImportRow]:
        rows = checked_rows(batch, sheet)
        checked.set()
        assert at_the_end.wait(5)
        return rows

    def slow_record(action: str, *args: Any, **kwargs: Any) -> AuditEvent:
        if action == "user.erased":
            at_the_end.set()
            time.sleep(0.3)
        return record(action, *args, **kwargs)

    def erase() -> None:
        assert checked.wait(5)
        erase_user(user)

    monkeypatch.setattr(jobs, "_checked_rows", wait_after)
    monkeypatch.setattr("engage.accounts.privacy.record", slow_record)
    assert race(run_pending_jobs, erase) == [None, None]

    batch.refresh_from_db()
    assert batch.status == "validated"
    assert _refused(batch)


@_race_guarantee
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("attempt", range(6))
def test_an_import_racing_the_approval_of_a_new_registration_ends_at_the_new_one(
    staff: User,
    registration: LTIRegistration,
    race: Callable[..., list[BaseException | None]],
    attempt: int,
) -> None:
    rows = ({**ROW, "source_id": f"p-{n}", "subject": f"sub-{n}"} for n in range(20))
    batch = start_apply(staff, check(staff, "people", *rows, lti_registration=registration))
    payload = {"batch_id": str(batch.pk), "attempt": batch.attempt}
    new = _registration("second", enabled=False)

    def approve() -> None:
        time.sleep(attempt * 0.02)
        approve_registration(new, approved_by=staff, supersede_same_issuer=True)

    assert race(lambda: run_apply(payload), approve) == [None, None]

    assert ImportedPerson.objects.filter(lti_registration=new).count() == 20
    assert LTIIdentity.objects.filter(registration=new).count() == 20
    batch.refresh_from_db()
    assert (batch.status, batch.counts["create"]) == ("applied", 20)


@_race_guarantee
@pytest.mark.django_db(transaction=True)
def test_an_approval_waits_for_an_import_that_was_uploaded_in_the_meantime(
    staff: User,
    registration: LTIRegistration,
    race: Callable[..., list[BaseException | None]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The approval has locked the imports that it found, and this one is not among them."""
    new = _registration("second", enabled=False)
    locked = QuerySet.select_for_update
    uploaded, running = threading.Event(), threading.Event()

    def upload_first(rows: QuerySet[Any], *args: Any, **kwargs: Any) -> QuerySet[Any]:
        if rows.model is LTIRegistration and not uploaded.is_set():
            assert race(lambda: check(staff, "people", ROW, lti_registration=registration)) == [
                None
            ]
            uploaded.set()
            assert running.wait(5)
        return locked(rows, *args, **kwargs)

    def add_people() -> None:
        """Take the locks of a job that applies the import."""
        assert uploaded.wait(5)
        with transaction.atomic():
            locked_batch(ImportBatch.objects.get().pk)
            running.set()
            time.sleep(0.3)
            create_imported_account(
                display_name="KHAN S", subject="sub-1", registration=registration
            )

    monkeypatch.setattr(QuerySet, "select_for_update", upload_first)
    assert race(
        lambda: approve_registration(new, approved_by=staff, supersede_same_issuer=True),
        add_people,
    ) == [None, None]

    assert ImportBatch.objects.get().lti_registration == new
    assert LTIIdentity.objects.get().registration == new
