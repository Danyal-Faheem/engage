"""Import files and rows hold personal data, so they are deleted once nobody needs them."""

from __future__ import annotations

import io
from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.imports.models import ImportBatch, ImportedRecord, ImportRow, ImportUpload
from engage.imports.services import apply_batch, create_batch, set_mapping
from engage.jobs.models import Job
from engage.jobs.services import run_pending_jobs
from engage.organizations.models import Organization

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
    """Run the purge and return its lines about imports."""
    out = io.StringIO()
    call_command("engage_purge_expired", stdout=out, **options)
    return [line for line in out.getvalue().splitlines() if "Import" in line]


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
