"""The background work of an import: read the file, check its rows and apply them.

A job can be taken over while it still runs, and a job can be queued again after staff changed
something. So every write locks the batch first and checks that this job still owns it: the status
is the one the job works in, and the attempt number is the one the job was queued with.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, InterfaceError, OperationalError, transaction
from django.utils import timezone

from engage.audit.services import record

from .files import ImportFileError, Sheet, read_sheet
from .models import ImportBatch, ImportRow, ImportUpload
from .records import KINDS, Outcome, RowCheck
from .rows import RowCleaner, error, errors_from, suggest_mapping
from .services import is_import_staff, locked_batch, queue_step

logger = logging.getLogger("engage.imports")

_Status = ImportBatch.Status
# How long one apply job works before it queues the next, so that other jobs get their turn.
APPLY_SECONDS = 60.0
_ROWS_PER_INSERT = 1000

_NOT_STAFF = "The person who started this is no longer campus staff. Ask a colleague to start it."
_FAILURES: dict[str, str] = {
    _Status.READING: "The file could not be read because of a technical problem. Try again.",
    _Status.VALIDATING: "The rows could not be checked because of a technical problem. Try again.",
    _Status.APPLYING: (
        "The import stopped because of a technical problem. The rows that were imported stay. "
        "Apply it again to import the rest."
    ),
}


def _owned(batch_id: UUID, attempt: int, status: ImportBatch.Status) -> ImportBatch | None:
    """Lock a batch for a job that still owns it.

    Args:
        batch_id: The batch.
        attempt: The attempt number the job was queued with.
        status: The status the job works in.

    Returns:
        The locked batch, or None when the job must stop.
    """
    batch = locked_batch(batch_id)
    return batch if batch.status == status and batch.attempt == attempt else None


def _fail(batch_id: UUID, attempt: int, status: ImportBatch.Status, message: str) -> None:
    """Mark a batch as failed, when the job still owns it.

    Args:
        batch_id: The batch.
        attempt: The attempt number the job was queued with.
        status: The status the job works in.
        message: What staff read. It never repeats a value from the file.
    """
    with transaction.atomic():
        batch = _owned(batch_id, attempt, status)
        if batch is None:
            return
        batch.status = _Status.FAILED
        batch.error_message = message
        batch.finished_at = timezone.now()
        batch.save(update_fields=["status", "error_message", "finished_at"])


def _job(payload: Mapping[str, Any]) -> tuple[UUID, int]:
    """Return the batch and the attempt number that a job was queued for."""
    return UUID(payload["batch_id"]), payload["attempt"]


def fail_parse(payload: dict[str, Any]) -> None:
    """Mark a batch as failed once reading it has failed for the last time."""
    _fail(*_job(payload), _Status.READING, _FAILURES[_Status.READING])


def fail_validate(payload: dict[str, Any]) -> None:
    """Mark a batch as failed once checking it has failed for the last time."""
    _fail(*_job(payload), _Status.VALIDATING, _FAILURES[_Status.VALIDATING])


def fail_apply(payload: dict[str, Any]) -> None:
    """Mark a batch as failed once applying it has failed for the last time."""
    _fail(*_job(payload), _Status.APPLYING, _FAILURES[_Status.APPLYING])


def _read_upload(batch: ImportBatch) -> Sheet:
    """Read the stored file of a batch."""
    content = ImportUpload.objects.values_list("content", flat=True).get(pk=batch.pk)
    return read_sheet(bytes(content), batch.file_format)


def parse_batch(payload: dict[str, Any]) -> None:
    """Read the columns of an uploaded file and suggest what they are.

    A file that cannot be read fails the batch at once, because another try would not help.

    Args:
        payload: The batch and attempt number of the job.
    """
    batch_id, attempt = _job(payload)
    batch = ImportBatch.objects.get(pk=batch_id)
    if batch.status != _Status.READING or batch.attempt != attempt:
        return
    try:
        sheet = _read_upload(batch)
    except ImportFileError as exc:
        _fail(batch_id, attempt, _Status.READING, str(exc))
        return
    headers = [header for header in sheet.headers if header]
    mapping = suggest_mapping(batch.kind, headers)
    last = (
        ImportBatch.objects.filter(kind=batch.kind, source_key=batch.source_key)
        .exclude(mapping={})
        .order_by("-created_at")
        .first()
    )
    if last is not None:
        known = {header: field for header, field in last.mapping.items() if header in headers}
        mapping = known | {
            header: field
            for header, field in mapping.items()
            if header not in known and field not in known.values()
        }
    with transaction.atomic():
        owned = _owned(batch_id, attempt, _Status.READING)
        if owned is None:
            return
        owned.headers = headers
        owned.mapping = mapping
        owned.status = _Status.UPLOADED
        owned.save(update_fields=["headers", "mapping", "status"])


def _checked_rows(batch: ImportBatch, sheet: Sheet) -> list[ImportRow]:
    """Check every row of a file and return the rows to store. Nothing is written.

    Args:
        batch: The batch, with its mapping.
        sheet: The file.

    Returns:
        One unsaved row for each row of the file.
    """
    columns = {
        batch.mapping[header]: index
        for index, header in enumerate(sheet.headers)
        if header in batch.mapping
    }
    cleaner = RowCleaner(batch.kind)
    width = len(sheet.headers)
    rows: list[ImportRow] = []
    seen: dict[tuple[str, str], int] = {}
    for number, cells in sheet.rows:
        values, errors = cleaner.clean(
            {
                field: cells[index] if index < len(cells) else None
                for field, index in columns.items()
            }
        )
        # In a CSV this means a comma without quotation marks, so the values are in the wrong
        # columns. In a workbook it is only a note beside the table.
        if batch.file_format == ImportBatch.FileFormat.CSV and any(cells[width:]):
            errors.append(
                error(
                    "",
                    "columns",
                    "This row has more cells than columns. Check its quotation marks.",
                )
            )
        person = values.get("person_source_id", "")
        source_id = next(
            (values[f] for f in ("source_id", "club_source_id", "event_source_id") if f in values),
            "",
        )
        if not errors:
            first = seen.setdefault((source_id, person), number)
            if first != number:
                errors.append(error("source_id", "repeated", f"Row {first} has the same ID."))
        rows.append(
            ImportRow(
                batch=batch,
                row_number=number,
                source_id=source_id[:255],
                person_source_id=person[:255],
                values=values,
                action=ImportRow.Action.ERROR if errors else "",
                errors=errors,
            )
        )
    valid = [row for row in rows if not row.errors]
    check = KINDS[batch.kind].check(batch, [row.values for row in valid])
    for row in valid:
        _store_outcome(row, _check_outcome(check, row))
    return rows


def _check_outcome(check: RowCheck, row: ImportRow) -> Outcome:
    """Return what a check decides about a row, with a refusal as an error outcome."""
    try:
        return check(row.values)
    except ValidationError as exc:
        return Outcome(ImportRow.Action.ERROR, notes=errors_from(exc))


def _store_outcome(row: ImportRow, outcome: Outcome) -> None:
    """Copy an outcome to the row, without saving it."""
    row.action = outcome.action
    row.errors = outcome.notes
    row.target_ref = outcome.target_ref


def _counts(actions: Mapping[str, int]) -> dict[str, int]:
    """Return the number of rows for every action, zeros included."""
    return {action.value: actions.get(action.value, 0) for action in ImportRow.Action}


def validate_batch(payload: dict[str, Any]) -> None:
    """Check every row of a file against Engage and store what the import would do.

    No club or event is locked. The rows of an earlier check are replaced in the transaction that
    marks the batch as checked, so staff never see half of a check.

    Args:
        payload: The batch and attempt number of the job.
    """
    batch_id, attempt = _job(payload)
    batch = ImportBatch.objects.select_related("created_by").get(pk=batch_id)
    if batch.status != _Status.VALIDATING or batch.attempt != attempt:
        return
    if not is_import_staff(batch.created_by):
        _fail(batch_id, attempt, _Status.VALIDATING, _NOT_STAFF)
        return
    try:
        sheet = _read_upload(batch)
    except ImportFileError as exc:
        _fail(batch_id, attempt, _Status.VALIDATING, str(exc))
        return
    rows = _checked_rows(batch, sheet)
    with transaction.atomic():
        owned = _owned(batch_id, attempt, _Status.VALIDATING)
        if owned is None:
            return
        ImportRow.objects.filter(batch=owned).delete()
        ImportRow.objects.bulk_create(rows, batch_size=_ROWS_PER_INSERT)
        owned.counts = _counts(Counter(row.action for row in rows))
        owned.status = _Status.VALIDATED
        owned.validated_at = timezone.now()
        owned.save(update_fields=["counts", "status", "validated_at"])
        record("import.validated", owned, actor=batch.created_by, changes=_audited(owned))


def _audited(batch: ImportBatch) -> dict[str, Any]:
    """Return what the audit log keeps about a batch: what it was and how many rows it had."""
    return {"kind": batch.kind, "source": batch.source_key, "counts": batch.counts}


def _apply_row(batch_id: UUID, attempt: int, row_id: int) -> bool:
    """Apply one row in its own transaction.

    The batch is locked first, and the row is read after that. A job that was taken over has the
    same attempt number as the one that took over, so ``applied_at`` tells whether the other one
    has already done this row.

    A problem with the row makes it an error row. A deadlock or a lost connection says nothing
    about the row, so it is raised and the whole job tries again.

    Args:
        batch_id: The batch.
        attempt: The attempt number the job was queued with.
        row_id: The row.

    Returns:
        False when the job no longer owns the batch and must stop.
    """
    with transaction.atomic():
        batch = _owned(batch_id, attempt, _Status.APPLYING)
        if batch is None:
            return False
        row = ImportRow.objects.filter(pk=row_id, applied_at__isnull=True).first()
        if row is None:
            return True
        actor = batch.applied_by
        if actor is None or not is_import_staff(actor):
            raise PermissionDenied(_NOT_STAFF)
        try:
            with transaction.atomic():
                outcome = KINDS[batch.kind].apply(actor, batch, row.values)
        except (OperationalError, InterfaceError):
            raise
        except ValidationError as exc:
            outcome = Outcome(ImportRow.Action.ERROR, notes=errors_from(exc))
        except IntegrityError:
            clash = "This clashes with a record that was added at the same time. Import it again."
            outcome = Outcome(ImportRow.Action.ERROR, notes=[error("", "conflict", clash)])
        except Exception as exc:
            logger.error("Row %s of import %s failed (%s)", row_id, batch_id, type(exc).__name__)
            failed = "This row could not be imported because of a technical problem."
            outcome = Outcome(ImportRow.Action.ERROR, notes=[error("", "failed", failed)])
        _store_outcome(row, outcome)
        row.applied_at = timezone.now()
        row.save(update_fields=["action", "errors", "target_ref", "applied_at"])
    return True


def _rows_to_apply(batch_id: UUID) -> list[int]:
    """Return the rows that are not done yet, in the order of the file."""
    waiting = ImportRow.objects.filter(batch_id=batch_id, applied_at__isnull=True)
    waiting = waiting.exclude(action=ImportRow.Action.ERROR).order_by("row_number")
    return list(waiting.values_list("pk", flat=True))


def run_apply(payload: dict[str, Any]) -> None:
    """Apply the checked rows, one transaction each, and queue the rest after about a minute.

    A job that is interrupted goes on with the rows that have no ``applied_at``.

    Args:
        payload: The batch and attempt number of the job.
    """
    batch_id, attempt = _job(payload)
    stop_at = time.monotonic() + APPLY_SECONDS
    for row_id in _rows_to_apply(batch_id):
        if time.monotonic() >= stop_at:
            with transaction.atomic():
                batch = _owned(batch_id, attempt, _Status.APPLYING)
                if batch is not None:
                    queue_step(batch, _Status.APPLYING)
            return
        try:
            if not _apply_row(batch_id, attempt, row_id):
                return
        except PermissionDenied:
            _fail(batch_id, attempt, _Status.APPLYING, _NOT_STAFF)
            return
    with transaction.atomic():
        batch = _owned(batch_id, attempt, _Status.APPLYING)
        if batch is None:
            return
        actions = ImportRow.objects.filter(batch=batch).values_list("action", flat=True)
        batch.counts = _counts(Counter(actions.order_by()))
        batch.status = _Status.APPLIED
        batch.applied_at = batch.finished_at = timezone.now()
        batch.save(update_fields=["counts", "status", "applied_at", "finished_at"])
        ImportUpload.objects.filter(pk=batch.pk).delete()
        record("import.applied", batch, actor=batch.applied_by, changes=_audited(batch))
