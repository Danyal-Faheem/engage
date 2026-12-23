"""What campus staff do with an import: upload, choose columns, apply, cancel, and decide seats.

The work on the rows is in ``jobs.py``. A batch is always locked first, before any other row, and
every change of status that starts a job queues that job in the same transaction.
"""

from __future__ import annotations

import hashlib
import logging
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import PurePath
from typing import Any, Protocol
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import QuerySet
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.services import record
from engage.identity.models import LoginProvider
from engage.jobs.models import Job
from engage.jobs.services import enqueue
from engage.lti.models import LTIRegistration
from engage.organizations.models import Membership, Organization
from engage.organizations.services import appoint_officer

from .files import MAX_UPLOAD_BYTES, ImportFileError, sniff_format
from .kinds import KINDS
from .models import ImportBatch, ImportedSeat, ImportRow, ImportUpload
from .people import SEAT_WAITS, closed_sign_in, identifies_by_address
from .rows import import_fields

logger = logging.getLogger("engage.imports")

IMPORT_PARSE_JOB = "imports.parse"
IMPORT_VALIDATE_JOB = "imports.validate"
IMPORT_APPLY_JOB = "imports.apply"

_Status = ImportBatch.Status
_Outcome = ImportedSeat.Outcome
# The results of a row that writes something.
WRITES = (ImportRow.Action.CREATE, ImportRow.Action.UPDATE)
# The job that moves a batch on from each working status.
_JOBS: dict[str, str] = {
    _Status.READING: IMPORT_PARSE_JOB,
    _Status.VALIDATING: IMPORT_VALIDATE_JOB,
    _Status.APPLYING: IMPORT_APPLY_JOB,
}
_DATA_GONE = "The data of this import was deleted. Upload the file again."
_PARTLY_IMPORTED = (
    "Some rows are imported already, so the columns cannot change. Import the rest, or upload the "
    "file again."
)
_ALREADY_STARTED = "This import has already started."
_CHECKED_AGAIN = "This import was checked again. Review it first."
_TIMED_OUT = "Nobody finished this import in time, so Engage cancelled it."


class UploadedContent(Protocol):
    """The part of Django's uploaded file that an import needs."""

    name: str | None
    size: int | None

    def read(self) -> bytes:
        """Return the whole file."""


def is_import_staff(user: User | None) -> bool:
    """Check whether a person may run imports.

    Args:
        user: The account, or None when it no longer exists.

    Returns:
        True for campus staff whose account is open.
    """
    return bool(user and user.is_staff and user.is_active and user.deleted_at is None)


def _require_staff(actor: User) -> None:
    """Raise PermissionDenied unless the actor may run imports."""
    if not is_import_staff(actor):
        raise PermissionDenied("Only campus staff can import data.")


def locked_batch(batch_id: UUID) -> ImportBatch:
    """Lock a batch and return its current state. This is the first lock of every import step."""
    return ImportBatch.objects.select_for_update().get(pk=batch_id)


def job_key(status: ImportBatch.Status, batch_id: UUID, attempt: int) -> str:
    """Return the queue's key for the job that works in a status."""
    return f"{_JOBS[status]}:{batch_id}:{attempt}"


def is_applying(batch_id: UUID, attempt: int) -> bool:
    """Check whether the job that applies an import still waits or runs.

    Args:
        batch_id: The import, with the status ``applying``.
        attempt: Its attempt number.

    Returns:
        False when the job is gone. The next purge then marks the import as failed.
    """
    return Job.objects.filter(
        dedupe_key=job_key(_Status.APPLYING, batch_id, attempt),
        status__in=(Job.Status.QUEUED, Job.Status.RUNNING),
    ).exists()


def queue_step(
    batch: ImportBatch,
    status: ImportBatch.Status,
    *,
    not_before: datetime | None = None,
    **extra: str,
) -> ImportBatch:
    """Move a locked batch to a working status and queue the job that does the work.

    The attempt number goes up each time. A job that was queued before then finds another number
    and stops, and the queue never confuses the new job with a finished one.

    Args:
        batch: The locked batch.
        status: ``reading``, ``validating`` or ``applying``.
        not_before: When the job may start. At once when omitted.
        **extra: What else the job needs to know.

    Returns:
        The saved batch.
    """
    batch.status = status
    batch.attempt += 1
    batch.error_message = ""
    batch.finished_at = None
    batch.save()
    enqueue(
        _JOBS[status],
        {"batch_id": str(batch.pk), "attempt": batch.attempt, **extra},
        dedupe_key=job_key(status, batch.pk, batch.attempt),
        not_before=not_before,
    )
    return batch


def create_batch(
    actor: User,
    *,
    kind: str,
    upload: UploadedContent,
    source_key: str,
    source_label: str,
    login_provider: LoginProvider | None = None,
    lti_registration: LTIRegistration | None = None,
) -> ImportBatch:
    """Store an uploaded file and queue reading it.

    The file goes into the database and never into media storage, which can be publicly readable.
    Only its size and first bytes are checked here. The worker does the rest.

    Args:
        actor: Campus staff member who uploads the file.
        kind: What the rows describe.
        upload: The uploaded file.
        source_key: Short name of the other system. Its ids are unique within it.
        source_label: Name of the other system as staff read it.
        login_provider: The sign-in that a people file names.
        lti_registration: The LTI platform that a people file names.

    Returns:
        The new batch.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If the kind cannot be imported, the sign-in is turned off, or the file or
            a field is refused.
    """
    _require_staff(actor)
    if kind not in KINDS:
        raise ValidationError({"kind": "This kind of file cannot be imported."})
    for field, source in (
        ("login_provider_id", login_provider),
        ("lti_registration_id", lti_registration),
    ):
        if problem := closed_sign_in(source):
            raise ValidationError({field: problem})
    if identifies_by_address(login_provider):
        raise ValidationError(
            {
                "login_provider_id": (
                    "This sign-in identifies people by email address, which can be given to "
                    "someone else later. Give it a subject attribute with a permanent ID first."
                )
            }
        )
    if upload.size is None or upload.size > MAX_UPLOAD_BYTES:
        raise ValidationError(
            {"file": "This file is over 5 MB. Split it into smaller files."}, code="too_large"
        )
    content = upload.read()
    try:
        file_format = sniff_format(content)
    except ImportFileError as exc:
        raise ValidationError({"file": str(exc)}) from None
    batch = ImportBatch(
        kind=kind,
        source_key=source_key,
        source_label=source_label.strip(),
        attempt=0,
        login_provider=login_provider,
        lti_registration=lti_registration,
        original_filename=PurePath(upload.name or "file").name[-255:],
        file_format=file_format,
        file_sha256=hashlib.sha256(content).hexdigest(),
        created_by=actor,
    )
    batch.full_clean()
    with transaction.atomic():
        batch.save()
        ImportUpload.objects.create(batch=batch, content=content)
        queue_step(batch, _Status.READING)
        record(
            "import.created",
            batch,
            actor=actor,
            changes={"kind": batch.kind, "source": batch.source_key},
        )
    return batch


@transaction.atomic
def read_again(actor: User, batch: ImportBatch) -> ImportBatch:
    """Queue reading a file again after the first try failed.

    Args:
        actor: Campus staff member.
        batch: A failed batch whose columns were never read.

    Returns:
        The batch, now ``reading``.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If the batch did not fail while reading, or its file was deleted.
    """
    _require_staff(actor)
    locked = locked_batch(batch.pk)
    if locked.status != _Status.FAILED or locked.headers:
        raise ValidationError("Only a file that could not be read can be read again.")
    _require_upload(locked)
    return queue_step(locked, _Status.READING)


def _require_upload(batch: ImportBatch) -> None:
    """Raise ValidationError when the uploaded file is gone."""
    if not ImportUpload.objects.filter(pk=batch.pk).exists():
        raise ValidationError(_DATA_GONE)


def _checked_mapping(batch: ImportBatch, mapping: Mapping[str, str]) -> dict[str, str]:
    """Return a mapping that names known columns and fields, each once, and all required fields.

    Args:
        batch: The batch, with its headers.
        mapping: Column name to field. An empty field leaves the column out.

    Returns:
        The field of every column of the file, which is empty for one that is left out. The next
        file of the source starts with it.

    Raises:
        ValidationError: If the mapping cannot be used.
    """
    chosen = {header: field for header, field in mapping.items() if field}
    fields = import_fields(batch.kind)
    if not chosen.keys() <= set(batch.headers):
        raise ValidationError({"mapping": "The file does not have one of these columns."})
    if not set(chosen.values()) <= fields.keys():
        raise ValidationError({"mapping": "One of these fields does not exist."})
    if len(set(chosen.values())) != len(chosen):
        raise ValidationError({"mapping": "Two columns are set to the same field."})
    missing = [
        name for name, required in fields.items() if required and name not in chosen.values()
    ]
    if missing:
        raise ValidationError({"mapping": f"Choose a column for: {', '.join(missing)}."})
    return {header: chosen.get(header, "") for header in batch.headers}


@transaction.atomic
def set_mapping(actor: User, batch: ImportBatch, mapping: Mapping[str, str]) -> ImportBatch:
    """Choose which column is which field, and queue the check of the rows.

    Args:
        actor: Campus staff member. The rows are checked in their name.
        batch: A batch whose columns were read.
        mapping: Column name to field. An empty field leaves the column out.

    Returns:
        The batch, now ``validating``.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If the batch is not waiting for this, has rows that are imported already,
            or the mapping cannot be used.
    """
    _require_staff(actor)
    locked = locked_batch(batch.pk)
    if locked.status not in (_Status.UPLOADED, _Status.VALIDATED, _Status.FAILED):
        raise ValidationError("The columns of this import cannot be changed now.")
    if locked.counts.get("written", 0):
        raise ValidationError(_PARTLY_IMPORTED)
    _require_upload(locked)
    if not locked.headers:
        raise ValidationError("This file has not been read yet.")
    locked.mapping = _checked_mapping(locked, mapping)
    locked.validated_at = None
    return queue_step(locked, _Status.VALIDATING, actor_id=str(actor.pk))


@transaction.atomic
def apply_batch(actor: User, batch: ImportBatch, *, validated_at: datetime | None) -> ImportBatch:
    """Queue the import of the checked rows, or of the rest after a failed import.

    Args:
        actor: Campus staff member. The records are created in their name.
        batch: A validated batch, or one that failed while it was applied.
        validated_at: The time of the check that the actor reviewed. A colleague can have chosen
            other columns since, and nobody has looked at those rows.

    Returns:
        The batch, now ``applying``.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If the actor reviewed another check, the rows were not checked or were
            deleted, or the sign-in of a file of people is turned off.
    """
    _require_staff(actor)
    locked = locked_batch(batch.pk)
    if locked.status in (_Status.APPLYING, _Status.APPLIED):
        raise ValidationError(_ALREADY_STARTED)
    if (
        locked.status not in (_Status.VALIDATED, _Status.FAILED)
        or locked.validated_at is None
        or locked.validated_at != validated_at
    ):
        raise ValidationError({"validated_at": _CHECKED_AGAIN})
    if not locked.headers:
        raise ValidationError(_DATA_GONE)
    if problem := closed_sign_in(locked.login_provider or locked.lti_registration):
        raise ValidationError(problem)
    locked.applied_by = actor
    return queue_step(locked, _Status.APPLYING)


def rows_with_remarks(rows: QuerySet[ImportRow]) -> QuerySet[ImportRow]:
    """Return the rows that create or update something and have a remark that staff should read.

    Every new officer has the remark that the seat waits, so that one alone does not count.

    Args:
        rows: The rows to choose from.

    Returns:
        The rows that ``counts.remarks`` of their batch counts.
    """
    return rows.filter(action__in=WRITES).exclude(errors=[]).exclude(errors__0__code=SEAT_WAITS)


def waiting_rows(rows: QuerySet[ImportRow]) -> QuerySet[ImportRow]:
    """Return the rows that an import has still to do.

    Args:
        rows: The rows to choose from.

    Returns:
        The rows that are not errors and not applied yet.
    """
    return rows.filter(applied_at__isnull=True).exclude(action=ImportRow.Action.ERROR)


def import_sources() -> list[dict[str, str]]:
    """Return the systems that were imported from before, with the last name staff gave each."""
    labels = dict(
        ImportBatch.objects.order_by("created_at").values_list("source_key", "source_label")
    )
    return [{"source_key": key, "source_label": label} for key, label in sorted(labels.items())]


def decide_seats(actor: User, seat_ids: Iterable[int], *, approve: bool) -> int:
    """Appoint the officers that a file named, or turn their seats down.

    Each seat has its own transaction, so one that cannot be given does not stop the others. It is
    marked as skipped with the reason. One that fails unexpectedly keeps waiting. No one is told
    about a seat.

    Args:
        actor: Campus staff member. The officers are appointed in their name.
        seat_ids: Primary keys of seats. One that is unknown or decided already is left alone.
        approve: True to appoint, False to decline.

    Returns:
        How many seats were decided.

    Raises:
        PermissionDenied: If the actor is not campus staff.
    """
    _require_staff(actor)
    outcomes: Counter[str] = Counter()
    for seat_id in dict.fromkeys(seat_ids):
        try:
            outcome = _decide_seat(actor, seat_id, approve=approve)
        except Exception as exc:
            if not connection.is_usable():
                raise
            # The message or the traceback could quote a name.
            logger.error("Deciding seat %s failed (%s)", seat_id, type(exc).__name__)
            continue
        if outcome is not None:
            outcomes[outcome] += 1
    if outcomes:
        record("import.seats_decided", None, actor=actor, changes=dict(outcomes))
    return outcomes.total()


@transaction.atomic
def _decide_seat(actor: User, seat_id: int, *, approve: bool) -> str | None:
    """Decide one seat and return the outcome, or None when it does not wait for a decision.

    The rows are locked in the documented order: user, organization, membership, then the seat.
    """
    found = ImportedSeat.objects.select_related("membership").filter(pk=seat_id).first()
    if found is None:
        return None
    member = User.objects.select_for_update(no_key=True).get(pk=found.membership.user_id)
    Organization.objects.select_for_update().get(pk=found.membership.organization_id)
    membership = Membership.objects.select_for_update().filter(pk=found.membership_id).first()
    seat = (
        ImportedSeat.objects.select_for_update(of=("self",))
        .select_related("position", "term")
        .filter(pk=seat_id, outcome=_Outcome.PENDING)
        .first()
    )
    # Two accounts can have been joined since the first read. The membership or the seat has moved
    # then, and the account locked here is the wrong one. The seat waits for the next decision.
    if (
        membership is None
        or membership.user_id != member.pk
        or seat is None
        or seat.membership_id != membership.pk
    ):
        return None
    seat.outcome = _Outcome.DECLINED
    if approve:
        seat.skip_reason = _seat_refusal(actor, member, membership, seat)
        seat.outcome = _Outcome.SKIPPED if seat.skip_reason else _Outcome.APPOINTED
    seat.decided_by = actor
    seat.decided_at = timezone.now()
    seat.save(update_fields=["outcome", "skip_reason", "decided_by", "decided_at"])
    return seat.outcome


def _seat_refusal(actor: User, member: User, membership: Membership, seat: ImportedSeat) -> str:
    """Appoint the officer of a locked seat, and return why not when that is not possible."""
    if not member.is_active:
        return "This person's account is closed."
    if membership.role == Membership.Role.OFFICER:
        return "This person is an officer of the club already."
    try:
        with transaction.atomic():
            appoint_officer(
                actor,
                membership,
                title="" if seat.position else seat.officer_title,
                position=seat.position,
                term=seat.term,
                ends_on=seat.ends_on,
                notify_member=False,
            )
    except ValidationError as exc:
        return str(exc.messages[0])[:200]
    return ""


@transaction.atomic
def cancel_batch(actor: User, batch: ImportBatch) -> ImportBatch:
    """Give up an import that is not running, and delete its file.

    This undoes nothing. When the import failed half-way, the rows it had written stay, and
    ``counts`` says how many there are.

    Args:
        actor: Campus staff member.
        batch: The batch.

    Returns:
        The batch, now ``cancelled``. One that is cancelled already is returned as it is.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If the import is running or done.
    """
    _require_staff(actor)
    locked = locked_batch(batch.pk)
    if locked.status in (_Status.APPLYING, _Status.APPLIED):
        raise ValidationError("This import has already started, so it cannot be cancelled.")
    if locked.status == _Status.CANCELLED:
        return locked
    cancel_locked(locked, actor=actor)
    return locked


def cancel_locked(batch: ImportBatch, *, actor: User | None) -> None:
    """Cancel a locked batch and delete its file.

    Args:
        batch: The locked batch.
        actor: Who cancelled it, or None for the system.
    """
    batch.status = _Status.CANCELLED
    batch.error_message = _TIMED_OUT if actor is None else ""
    batch.finished_at = timezone.now()
    batch.save(update_fields=["status", "error_message", "finished_at"])
    ImportUpload.objects.filter(pk=batch.pk).delete()
    changes: dict[str, Any] = {
        "kind": batch.kind,
        "source": batch.source_key,
        "written": batch.counts.get("written", 0),
    }
    record("import.cancelled", batch, actor=actor, changes=changes)
