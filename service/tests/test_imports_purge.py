"""Import files and rows hold personal data, so they are deleted once nobody needs them."""

from __future__ import annotations

import io
import logging
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider, ProviderAccount
from engage.identity.services import (
    InactiveUserError,
    create_imported_account,
    resolve_provider_user,
)
from engage.imports.models import (
    ErasedImportKey,
    ImportBatch,
    ImportedPerson,
    ImportedRecord,
    ImportRow,
    ImportUpload,
)
from engage.imports.purge import purge_unclaimed_accounts
from engage.imports.services import apply_batch, create_batch, set_mapping
from engage.integrations.models import WebhookEndpoint, WebhookEventType
from engage.jobs.models import Job
from engage.jobs.services import run_pending_jobs
from engage.lti.models import LTIIdentity, LTIRegistration
from engage.organizations.models import Membership, Organization
from imports_support import NOTHING, run, sent

STATUSES = ["reading", "uploaded", "validating", "validated", "failed", "applying", "applied"]


@pytest.fixture
def staff(db: None) -> User:
    """The staff member who uploads files."""
    return User.objects.create_user(email="imp-staff@example.edu", is_staff=True)


def batch_in(staff: User, status: str) -> ImportBatch:
    """Return an import that has got as far as ``status``, with one row and its working data."""
    batch = create_batch(
        staff,
        kind="clubs",
        upload=SimpleUploadedFile("file.csv", f"source_id,name\n{status},{status} club\n".encode()),
        source_key="old",
        source_label="Old",
    )
    if status != "reading":
        run_pending_jobs()
        batch.refresh_from_db()
    if status not in {"reading", "uploaded"}:
        batch = set_mapping(staff, batch, batch.mapping)
    if status not in {"reading", "uploaded", "validating"}:
        run_pending_jobs()
        batch.refresh_from_db()
    if status in {"applying", "applied"}:
        batch = apply_batch(staff, batch)
    if status == "applied":
        run_pending_jobs()
        batch.refresh_from_db()
    if status == "failed":
        batch.status = status
        batch.finished_at = timezone.now()
        batch.save()
    assert batch.status == status
    return batch


def age(batch: ImportBatch, **ago: Any) -> None:
    """Make an import older: when it was uploaded and, if it ended, when it did."""
    then = timezone.now() - timedelta(**ago)
    ImportBatch.objects.filter(pk=batch.pk).update(created_at=then)
    ImportBatch.objects.filter(pk=batch.pk, finished_at__isnull=False).update(finished_at=then)


def purge(**options: Any) -> list[str]:
    """Run the purge and return its lines about the files and rows of imports."""
    out = io.StringIO()
    call_command("engage_purge_expired", stdout=out, **options)
    return [
        line
        for line in out.getvalue().splitlines()
        if "ImportUpload" in line or "ImportRow" in line
    ]


@pytest.mark.parametrize("status", STATUSES[::-1])
def test_a_file_waits_seven_days_for_staff(staff: User, status: str) -> None:
    batch = batch_in(staff, status)
    had_file = status != "applied"

    age(batch, days=6, hours=23)
    assert purge()[0] == "ImportUpload: 0 row(s) purged."
    batch.refresh_from_db()
    assert (batch.status, ImportUpload.objects.exists()) == (status, had_file)

    age(batch, days=7, minutes=1)
    purge()
    batch.refresh_from_db()
    kept = status in {"failed", "applying", "applied"}
    assert batch.status == (status if kept else "cancelled")
    assert ImportUpload.objects.exists() == (status == "applying")
    cancelled = AuditEvent.objects.filter(action="import.cancelled", actor=None)
    assert cancelled.exists() == (not kept)
    assert ("Engage cancelled it" in batch.error_message) == (not kept)
    # The rows are kept for staff to read, and wait for their own date.
    assert batch.headers == ([] if status == "reading" else ["source_id", "name"])


def test_the_rows_go_after_the_retention_time_and_the_record_of_the_import_stays(
    staff: User,
) -> None:
    done, failed = batch_in(staff, "applied"), batch_in(staff, "failed")

    for batch in (done, failed):
        age(batch, days=29, hours=23)
    assert purge() == ["ImportUpload: 1 row(s) purged.", "ImportRow: 0 row(s) purged."]
    assert ImportRow.objects.count() == 2

    for batch in (done, failed):
        age(batch, days=30, minutes=1)
    assert purge() == ["ImportUpload: 0 row(s) purged.", "ImportRow: 2 row(s) purged."]
    assert not ImportRow.objects.exists()
    for batch in (done, failed):
        batch.refresh_from_db()
        assert (batch.headers, batch.mapping) == ([], {})
        assert batch.counts["create"] == 1
        with pytest.raises(ValidationError):
            apply_batch(staff, batch)
    assert (done.status, done.created_by) == ("applied", staff)
    assert Organization.objects.filter(name="applied club").exists()
    assert ImportedRecord.objects.exists()
    assert purge() == ["ImportUpload: 0 row(s) purged.", "ImportRow: 0 row(s) purged."]


def test_a_shorter_retention_time_covers_the_file_and_an_import_that_waits(
    staff: User, settings: Any
) -> None:
    settings.ENGAGE_IMPORT_RETENTION_DAYS = 2
    batch = batch_in(staff, "validated")

    age(batch, days=2, minutes=1)
    purge()
    batch.refresh_from_db()
    assert (batch.status, ImportUpload.objects.exists()) == ("cancelled", False)

    age(batch, days=2, minutes=1)
    assert purge()[1] == "ImportRow: 1 row(s) purged."


def test_a_dry_run_counts_the_same_and_deletes_nothing(staff: User) -> None:
    for status in STATUSES:
        age(batch_in(staff, status), days=31)
        Job.objects.update(status=Job.Status.SUCCEEDED)
    before = list(ImportBatch.objects.order_by("pk").values())

    counted = purge(dry_run=True)

    assert counted == [
        "[DRY-RUN] ImportUpload: 5 row(s) would be purged.",
        "[DRY-RUN] ImportRow: 2 row(s) would be purged.",
    ]
    assert list(ImportBatch.objects.order_by("pk").values()) == before
    assert purge() == ["ImportUpload: 5 row(s) purged.", "ImportRow: 2 row(s) purged."]


def test_an_import_that_is_running_keeps_its_rows_however_old_its_file_is(staff: User) -> None:
    """A failed import can be applied again weeks after the upload."""
    batch = batch_in(staff, "failed")
    age(batch, days=29)
    purge()
    batch = apply_batch(staff, batch)
    age(batch, days=40)

    purge()
    run_pending_jobs()

    batch.refresh_from_db()
    assert (batch.status, batch.counts["create"]) == ("applied", 1)


def test_an_import_whose_job_is_gone_is_marked_as_failed_and_can_be_repeated(staff: User) -> None:
    """The database can be away at the moment that the job wants to mark the import as failed."""
    batch = batch_in(staff, "applying")
    Job.objects.filter(kind="imports.apply").update(status=Job.Status.FAILED)

    purge()

    batch.refresh_from_db()
    assert batch.status == "failed"
    assert batch.rows.count() == 1
    apply_batch(staff, batch)
    run_pending_jobs()
    batch.refresh_from_db()
    assert batch.status == "applied"


# Accounts that nobody ever used


SARA = {"source_id": "p-1", "subject": "sub-1", "display_name": "KHAN S"}
PROFILE = Profile(external_user_id="sub-1", username="sara", email="sara@example.edu", name="Sara")


@pytest.fixture
def provider(db: None) -> LoginProvider:
    """The sign-in that the people in a file use."""
    return LoginProvider.objects.create(
        kind="openedx",
        name="Open edX",
        base_url="https://lms.example.edu",
        client_id="c",
        client_secret_env="TEST_SECRET",
    )


def _imported(staff: User, provider: LoginProvider, **ago: Any) -> User:
    """Import a person, that long ago."""
    run(staff, "people", SARA, login_provider=provider)
    then = timezone.now() - timedelta(**ago)
    User.objects.filter(unclaimed_since__isnull=False).update(unclaimed_since=then)
    ImportedPerson.objects.update(last_imported_at=then)
    return ProviderAccount.objects.get(external_user_id="sub-1").user


# Webhooks are queued after a commit, so this needs real transactions.
@pytest.mark.django_db(transaction=True)
def test_an_account_that_nobody_used_is_erased_after_the_set_time(
    staff: User, provider: LoginProvider, caplog: pytest.LogCaptureFixture
) -> None:
    WebhookEndpoint.objects.create(
        name="Campus", url="https://hooks.example.edu/engage", events=list(WebhookEventType.values)
    )
    user = _imported(staff, provider, days=399, hours=23)
    club = Organization.objects.create(slug="chess", name="Chess")
    Membership.objects.create(organization=club, user=user, role="officer", state="active")
    assert purge_unclaimed_accounts(now=timezone.now()) == {"User": 0, "ImportedPerson": 0}

    later = timezone.now() + timedelta(hours=2)
    counted = purge_unclaimed_accounts(now=later, dry_run=True)
    assert ProviderAccount.objects.count() == 1
    with caplog.at_level(logging.WARNING, logger="engage.imports"):
        assert purge_unclaimed_accounts(now=later)["User"] == counted["User"] == 1

    user.refresh_from_db()
    assert user.deleted_at is not None
    assert (user.is_active, user.unclaimed_since, user.display_name) == (
        False,
        None,
        "Former member",
    )
    assert Membership.objects.get().state == "left"
    assert not ImportedPerson.objects.exists()
    assert not ProviderAccount.objects.exists()
    assert "Club chess lost an officer" in caplog.text
    assert "KHAN" not in caplog.text and str(user.pk) not in caplog.text
    assert sent() == NOTHING

    # Nobody asked for this, so the next file can bring the person back.
    assert not ErasedImportKey.objects.exists()
    assert run(staff, "people", SARA, login_provider=provider).counts["create"] == 1


def test_an_account_whose_sign_in_was_unlinked_is_erased_too(
    staff: User, provider: LoginProvider
) -> None:
    user = _imported(staff, provider, days=401)
    ProviderAccount.objects.all().delete()

    assert purge_unclaimed_accounts(now=timezone.now()) == {"User": 1, "ImportedPerson": 1}

    user.refresh_from_db()
    assert user.deleted_at is not None


@pytest.mark.parametrize("used", ["signed_in", "imported_again", "last_login", "staff"])
def test_no_other_account_is_erased(staff: User, provider: LoginProvider, used: str) -> None:
    user = _imported(staff, provider, days=401)
    if used == "signed_in":
        resolve_provider_user(provider, PROFILE)
    elif used == "imported_again":
        run(staff, "people", SARA, login_provider=provider)
    elif used == "last_login":
        User.objects.filter(pk=user.pk).update(last_login=timezone.now())
    else:
        User.objects.filter(pk=user.pk).update(is_staff=True)

    call_command("engage_purge_expired", stdout=io.StringIO())

    user.refresh_from_db()
    assert (user.deleted_at, user.is_active) == (None, True)
    # The link to the other system goes all the same, unless a file had the person again.
    assert ImportedPerson.objects.exists() == (used == "imported_again")


def test_the_link_of_a_person_without_a_sign_in_goes_with_the_next_purge(
    staff: User, provider: LoginProvider
) -> None:
    """An erasure that meets an approval of the LTI platform can miss it."""
    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="engage",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    people = [{**SARA, "source_id": f"p-{n}", "subject": f"sub-{n}"} for n in range(4)]
    run(staff, "people", *people[:2], login_provider=provider)
    run(staff, "people", *people[2:], lti_registration=registration)
    ProviderAccount.objects.filter(external_user_id="sub-1").delete()
    LTIIdentity.objects.filter(subject="sub-3").delete()
    # The same ID at another sign-in is somebody else.
    LTIIdentity.objects.create(registration=registration, subject="sub-1", user=staff)

    counted = purge_unclaimed_accounts(now=timezone.now(), dry_run=True)

    assert purge_unclaimed_accounts(now=timezone.now()) == counted
    assert counted == {"User": 0, "ImportedPerson": 2}
    assert set(ImportedPerson.objects.values_list("source_id", flat=True)) == {"p-0", "p-2"}


def test_an_account_that_staff_closed_stays_closed(staff: User, provider: LoginProvider) -> None:
    """Without the account, its person could sign in and would get a new, open one."""
    user = _imported(staff, provider, days=900)
    User.objects.filter(pk=user.pk).update(is_active=False)

    assert purge_unclaimed_accounts(now=timezone.now())["User"] == 0

    user.refresh_from_db()
    assert (user.is_active, user.deleted_at) == (False, None)
    with pytest.raises(InactiveUserError):
        resolve_provider_user(provider, PROFILE)


def test_one_run_erases_a_limited_number_and_the_next_takes_the_rest(
    staff: User, provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("engage.imports.purge.ACCOUNTS_PER_RUN", 2)
    people = ({**SARA, "source_id": f"p-{n}", "subject": f"sub-{n}"} for n in range(3))
    run(staff, "people", *people, login_provider=provider)
    later = timezone.now() + timedelta(days=401)

    assert [purge_unclaimed_accounts(now=later)["User"] for _ in range(3)] == [2, 1, 0]


def test_the_time_can_be_set(staff: User, provider: LoginProvider, settings: Any) -> None:
    settings.ENGAGE_IMPORT_UNCLAIMED_DAYS = 10
    _imported(staff, provider, days=11)
    out = io.StringIO()

    call_command("engage_purge_expired", stdout=out)

    assert "\nUser: 1 row(s) purged.\n" in out.getvalue()


@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="needs two connections at the same time, so PostgreSQL only",
)
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("delay", [0.0, 0.003, 0.006, 0.01, 0.015, 0.02, 0.03])
@pytest.mark.parametrize("other", ["sign_in", "import"])
def test_a_person_who_turns_up_during_the_purge_always_has_an_account(
    staff: User,
    provider: LoginProvider,
    race: Callable[..., list[BaseException | None]],
    delay: float,
    other: str,
) -> None:
    _imported(staff, provider, days=401)

    def turn_up() -> None:
        time.sleep(delay)
        if other == "sign_in":
            resolve_provider_user(provider, PROFILE)
        else:
            create_imported_account(display_name="KHAN S", subject="sub-1", provider=provider)

    assert race(lambda: purge_unclaimed_accounts(now=timezone.now()), turn_up) == [None, None]

    user = ProviderAccount.objects.get().user
    assert (user.is_active, user.deleted_at) == (True, None)
    assert user.display_name == ("Sara" if other == "sign_in" else "KHAN S")
    assert (user.unclaimed_since is None) == (other == "sign_in")
