"""Helpers that take an import file through the steps that staff and the worker do."""

from __future__ import annotations

import csv
import io
from typing import Any

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile

from engage.accounts.models import User
from engage.imports.models import ImportBatch, ImportRow
from engage.imports.services import apply_batch, create_batch, set_mapping
from engage.jobs.models import Job
from engage.jobs.services import run_pending_jobs
from engage.lti.models import AgsScoreJob
from engage.notifications.models import Notification, OutboundEmail

NOTHING = dict.fromkeys(("jobs", "notices", "emails", "grades"), 0)


def check(
    staff: User, kind: str, *rows: dict[str, str], source: str = "old", **binding: Any
) -> ImportBatch:
    """Upload rows and take them as far as staff can review them."""
    text = io.StringIO()
    names = list(dict.fromkeys(name for row in rows for name in row))
    writer = csv.DictWriter(text, names)
    writer.writeheader()
    writer.writerows(rows)
    return check_file(staff, kind, text.getvalue().encode(), source=source, **binding)


def check_file(
    staff: User, kind: str, content: bytes, *, source: str = "old", **binding: Any
) -> ImportBatch:
    """Upload a file and take it as far as staff can review it."""
    batch = create_batch(
        staff,
        kind=kind,
        upload=SimpleUploadedFile("file", content),
        source_key=source,
        source_label=source.title(),
        **binding,
    )
    run_pending_jobs()
    batch.refresh_from_db()
    set_mapping(staff, batch, batch.mapping)
    run_pending_jobs()
    batch.refresh_from_db()
    assert batch.status == "validated", batch.error_message
    return batch


def start_apply(staff: User, batch: ImportBatch) -> ImportBatch:
    """Start an import as it stands in this copy, without running its job."""
    return apply_batch(staff, batch, validated_at=batch.validated_at)


def apply(staff: User, batch: ImportBatch) -> ImportBatch:
    """Apply a checked import and return it finished."""
    start_apply(staff, batch)
    run_pending_jobs()
    batch.refresh_from_db()
    assert batch.status == "applied", batch.error_message
    return batch


def run(
    staff: User, kind: str, *rows: dict[str, str], source: str = "old", **binding: Any
) -> ImportBatch:
    """Import rows. The check must have said what then happened."""
    batch = check(staff, kind, *rows, source=source, **binding)
    expected = batch.counts
    assert expected["written"] == 0
    # An account that existed is connected to the person of the row.
    connected = ImportRow.objects.filter(batch=batch, errors__0__code="in_use").count()
    written = expected["create"] + expected["update"] + connected
    assert apply(staff, batch).counts == {**expected, "written": written}
    return batch


def outcome(batch: ImportBatch, number: int = 2) -> tuple[str, list[tuple[str, str]]]:
    """Return the action of a row, and the field and code of each entry on it."""
    row = batch.rows.get(row_number=number)
    return row.action, [(entry["field"], entry["code"]) for entry in row.errors]


def sent() -> dict[str, int]:
    """Count all that leaves Engage or tells a person something. Webhooks and push are jobs."""
    return {
        "jobs": Job.objects.exclude(kind__startswith="imports.").count(),
        "notices": Notification.objects.count(),
        "emails": OutboundEmail.objects.count() + len(mail.outbox),
        "grades": AgsScoreJob.objects.count(),
    }
