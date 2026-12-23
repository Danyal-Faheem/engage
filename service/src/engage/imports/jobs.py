"""The background work of an import: read the file, check its rows and apply them.

A job can be taken over while it still runs, and a job can be queued again after staff changed
something. So every write locks the batch first and checks that this job still owns it: the status
is the one the job works in, and the attempt number is the one the job was queued with.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import timedelta
from itertools import groupby
from operator import itemgetter
from typing import Any
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import IntegrityError, InterfaceError, OperationalError, transaction
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.services import record
from engage.organizations.models import Membership

from .files import ImportFileError, Sheet, read_sheet
from .kinds import KINDS
from .models import ImportBatch, ImportKind, ImportRow, ImportUpload
from .people import IN_USE, closed_sign_in, erased_outcome, rows_of_erased_people
from .records import Outcome, RowCheck
from .rows import MIDNIGHT, RowCleaner, error, errors_from, suggest_mapping
from .services import (
    WRITES,
    is_applying,
    is_import_staff,
    locked_batch,
    queue_step,
    rows_with_remarks,
    waiting_rows,
)

logger = logging.getLogger("engage.imports")

_Status = ImportBatch.Status
# How long one apply job works before it queues the next.
APPLY_SECONDS = 60.0
# The next one is not due for this long. The worker sends reminders only once nothing is due, and a
# long import would keep it from them. With nothing due it sleeps for its whole interval, which is
# 30 seconds unless it was started with another one, so that is the usual pause.
_PAUSE = timedelta(seconds=5)
_ROWS_PER_INSERT = 1000
# Their accounts stay locked until the group is done, so it must be short.
_ROWS_PER_GROUP = 200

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
        field: index
        for index, header in enumerate(sheet.headers)
        if (field := batch.mapping.get(header))
    }
    cleaner = RowCleaner(batch.kind)
    width = len(sheet.headers)
    rows: list[ImportRow] = []
    remarks: dict[int, list[dict[str, str]]] = {}
    seen: dict[tuple[str, str], int] = {}
    for number, cells in sheet.rows:
        named = {
            field: cells[index] if index < len(cells) else None for field, index in columns.items()
        }
        values, errors = cleaner.clean(named)
        remarks[number] = cleaner.remarks(named)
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
        person = values.get(
            "source_id" if batch.kind == ImportKind.PEOPLE else "person_source_id", ""
        )
        source_id = next(
            (values[f] for f in ("source_id", "club_source_id", "event_source_id") if f in values),
            "",
        )
        if not errors:
            first = seen.setdefault((source_id, person), number)
            if first != number:
                # A membership or an attendance is known by two IDs, so the whole row is repeated.
                errors.append(
                    error("", "repeated", f"Row {first} has the same IDs.")
                    if batch.kind in (ImportKind.MEMBERSHIPS, ImportKind.ATTENDANCE)
                    else error("source_id", "repeated", f"Row {first} has the same ID.")
                )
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
        if row.action in WRITES:
            row.errors = [*remarks[row.row_number], *row.errors]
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
    row.changed = outcome.changed
    row.target_ref = outcome.target_ref
    if outcome.forget:
        row.values = {}
        row.source_id = row.person_source_id = ""


def _counts(batch: ImportBatch) -> dict[str, int]:
    """Count the stored rows of a batch: by action, with a remark, and with an officer seat.

    What was written so far is carried over.
    """
    rows = ImportRow.objects.filter(batch=batch)
    found = Counter(rows.order_by().values_list("action", flat=True))
    counts = {action.value: found[action.value] for action in ImportRow.Action}
    counts["officer_pending"] = rows.filter(
        action=ImportRow.Action.CREATE,
        values__role=Membership.Role.OFFICER,
        values__left_on__isnull=True,
    ).count()
    counts["remarks"] = rows_with_remarks(rows).count()
    counts["written"] = batch.counts.get("written", 0)
    return counts


def validate_batch(payload: dict[str, Any]) -> None:
    """Check every row of a file against Engage and store what the import would do.

    No club or event is locked. The rows of an earlier check are replaced in the transaction that
    marks the batch as checked, so staff never see half of a check.

    Args:
        payload: The batch and attempt number of the job, and who chose the columns.
    """
    batch_id, attempt = _job(payload)
    batch = ImportBatch.objects.get(pk=batch_id)
    if batch.status != _Status.VALIDATING or batch.attempt != attempt:
        return
    actor = User.objects.filter(pk=payload["actor_id"]).first()
    if not is_import_staff(actor):
        _fail(batch_id, attempt, _Status.VALIDATING, _NOT_STAFF)
        return
    try:
        sheet = _read_upload(batch)
    except ImportFileError as exc:
        _fail(batch_id, attempt, _Status.VALIDATING, str(exc))
        return
    checked_at = timezone.now()
    rows = _checked_rows(batch, sheet)
    with transaction.atomic():
        owned = _owned(batch_id, attempt, _Status.VALIDATING)
        if owned is None:
            return
        if owned.kind == ImportKind.PEOPLE:
            for row in rows_of_erased_people(owned, rows):
                _store_outcome(row, erased_outcome())
        ImportRow.objects.filter(batch=owned).delete()
        ImportRow.objects.bulk_create(rows, batch_size=_ROWS_PER_INSERT)
        owned.counts = _counts(owned)
        owned.status = _Status.VALIDATED
        # Not the end of the check: what another import writes meanwhile may be missing in it.
        owned.validated_at = checked_at
        owned.save(update_fields=["counts", "status", "validated_at"])
        record("import.validated", owned, actor=actor, changes=_audited(owned))


def _audited(batch: ImportBatch) -> dict[str, Any]:
    """Return what the audit log keeps about a batch: what it was and how many rows it had."""
    return {"kind": batch.kind, "source": batch.source_key, "counts": batch.counts}


class _StoppedError(Exception):
    """Raised when no row of an import may be applied now. Staff read its text."""


class _GroupFailedError(Exception):
    """Raised when rows that are applied together must be applied one at a time instead."""


def _outcome(actor: User, batch: ImportBatch, row: ImportRow) -> Outcome:
    """Apply one row and return what happened. A problem with the row makes it an error row.

    A deadlock or a lost connection says nothing about the row, so it is raised.
    """
    try:
        with transaction.atomic():
            return KINDS[batch.kind].apply(actor, batch, row.values)
    except (OperationalError, InterfaceError):
        raise
    except ValidationError as exc:
        return Outcome(ImportRow.Action.ERROR, notes=errors_from(exc))
    except IntegrityError:
        clash = "This clashes with a record that was added at the same time. Import it again."
        return Outcome(ImportRow.Action.ERROR, notes=[error("", "conflict", clash)])
    except Exception as exc:
        logger.error(
            "Row %s of import %s failed (%s)", row.row_number, batch.pk, type(exc).__name__
        )
        failed = "This row could not be imported because of a technical problem."
        return Outcome(ImportRow.Action.ERROR, notes=[error("", "failed", failed)])


def _group_outcomes(actor: User, batch: ImportBatch, rows: Sequence[ImportRow]) -> list[Outcome]:
    """Apply rows that belong together.

    Raises:
        _GroupFailedError: If one of them failed. Nothing of the group is kept then.
    """
    apply_group = KINDS[batch.kind].apply_group
    if apply_group is None:
        raise _GroupFailedError
    try:
        return apply_group(actor, batch, [row.values for row in rows])
    except (OperationalError, InterfaceError):
        raise
    except Exception as exc:
        raise _GroupFailedError from exc


def _apply_rows(batch_id: UUID, attempt: int, row_ids: Sequence[int]) -> bool:
    """Apply one row, or some rows that belong together, in one transaction.

    The batch is locked first, and the rows are read after that. A job that was taken over has the
    same attempt number as the one that took over, so ``applied_at`` tells whether the other one
    has already done a row.

    Args:
        batch_id: The batch.
        attempt: The attempt number the job was queued with.
        row_ids: The rows.

    Returns:
        False when the job no longer owns the batch and must stop.

    Raises:
        _StoppedError: If the person who started the import is not campus staff any more, or the
            sign-in of a file of people was turned off.
        _GroupFailedError: If several rows were given and one of them failed.
    """
    with transaction.atomic():
        batch = _owned(batch_id, attempt, _Status.APPLYING)
        if batch is None:
            return False
        rows = list(
            ImportRow.objects.filter(pk__in=row_ids, applied_at__isnull=True).order_by("row_number")
        )
        actor = batch.applied_by
        if actor is None or not is_import_staff(actor):
            raise _StoppedError(_NOT_STAFF)
        # The batch is locked, so an approval has not moved it to another registration since.
        if problem := closed_sign_in(batch.login_provider or batch.lti_registration):
            raise _StoppedError(problem)
        outcomes = (
            _group_outcomes(actor, batch, rows)
            if len(rows) > 1
            else [_outcome(actor, batch, row) for row in rows]
        )
        for row, outcome in zip(rows, outcomes, strict=True):
            if row.action == outcome.action == ImportRow.Action.CREATE:
                # What the check told staff about this new record is still true.
                outcome = replace(outcome, notes=row.errors)
            elif outcome.action in WRITES:
                about_cells = [note for note in row.errors if note["code"] == MIDNIGHT]
                outcome = replace(outcome, notes=[*about_cells, *outcome.notes])
            _store_outcome(row, outcome)
            row.applied_at = timezone.now()
        written_fields = ["action", "errors", "changed", "target_ref", "applied_at"]
        if any(outcome.forget for outcome in outcomes):
            written_fields += ["values", "source_id", "person_source_id"]
        ImportRow.objects.bulk_update(rows, written_fields)
        # A person who has an account already is connected to it, and the memberships rely on that.
        written = sum(
            row.action in WRITES or any(note["code"] == IN_USE for note in row.errors)
            for row in rows
            if row.action != ImportRow.Action.ERROR
        )
        if written:
            batch.counts["written"] = batch.counts.get("written", 0) + written
            batch.save(update_fields=["counts"])
    return True


def _rows_to_apply(batch: ImportBatch) -> Iterator[list[int]]:
    """Return the rows that are not done yet, in the lists that are applied together.

    Each row is on its own, in the order of the file, unless the kind can apply several. Then the
    rows with the same source id, such as the people at one event, go together.
    """
    waiting = waiting_rows(ImportRow.objects.filter(batch=batch))
    if KINDS[batch.kind].apply_group is None:
        for pk in list(waiting.order_by("row_number").values_list("pk", flat=True)):
            yield [pk]
        return
    ordered = list(waiting.order_by("source_id", "row_number").values_list("source_id", "pk"))
    for _source_id, group in groupby(ordered, key=itemgetter(0)):
        pks = [pk for _source_id, pk in group]
        for start in range(0, len(pks), _ROWS_PER_GROUP):
            yield pks[start : start + _ROWS_PER_GROUP]


def run_apply(payload: dict[str, Any]) -> None:
    """Apply the checked rows in short transactions, and queue the rest after about a minute.

    A job that is interrupted goes on with the rows that have no ``applied_at``. One import runs at
    a time, the one that was uploaded first. With two, one of them would always be due, and the
    worker would not get to reminders, emails and grades.

    Args:
        payload: The batch and attempt number of the job.
    """
    batch_id, attempt = _job(payload)
    with transaction.atomic():
        batch = _owned(batch_id, attempt, _Status.APPLYING)
        if batch is None:
            return
        earlier = ImportBatch.objects.filter(
            status=_Status.APPLYING, created_at__lt=batch.created_at
        )
        if any(is_applying(*job) for job in earlier.values_list("pk", "attempt")):
            queue_step(batch, _Status.APPLYING, not_before=timezone.now() + _PAUSE)
            return
    stop_at = time.monotonic() + APPLY_SECONDS
    for row_ids in _rows_to_apply(batch):
        if time.monotonic() >= stop_at:
            with transaction.atomic():
                batch = _owned(batch_id, attempt, _Status.APPLYING)
                if batch is not None:
                    queue_step(batch, _Status.APPLYING, not_before=timezone.now() + _PAUSE)
            return
        try:
            try:
                still_owned = _apply_rows(batch_id, attempt, row_ids)
            except _GroupFailedError:
                still_owned = all(_apply_rows(batch_id, attempt, [row_id]) for row_id in row_ids)
            if not still_owned:
                return
        except _StoppedError as exc:
            _fail(batch_id, attempt, _Status.APPLYING, str(exc))
            return
    with transaction.atomic():
        batch = _owned(batch_id, attempt, _Status.APPLYING)
        if batch is None:
            return
        batch.counts = _counts(batch)
        batch.status = _Status.APPLIED
        batch.applied_at = batch.finished_at = timezone.now()
        batch.save(update_fields=["counts", "status", "applied_at", "finished_at"])
        ImportUpload.objects.filter(pk=batch.pk).delete()
        record("import.applied", batch, actor=batch.applied_by, changes=_audited(batch))
