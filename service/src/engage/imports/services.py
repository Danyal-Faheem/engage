"""What campus staff do with an import: upload, choose columns, apply and cancel.

The work on the rows is in ``jobs.py``. A batch is always locked first, before any other row, and
every change of status that starts a job queues that job in the same transaction.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import PurePath
from typing import Any, Protocol
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.services import record
from engage.identity.models import LoginProvider
from engage.jobs.services import enqueue
from engage.lti.models import LTIRegistration

from .files import MAX_UPLOAD_BYTES, ImportFileError, sniff_format
from .kinds import KINDS
from .models import ImportBatch, ImportUpload
from .people import identifies_by_address
from .rows import import_fields

IMPORT_PARSE_JOB = "imports.parse"
IMPORT_VALIDATE_JOB = "imports.validate"
IMPORT_APPLY_JOB = "imports.apply"

_Status = ImportBatch.Status
# The job that moves a batch on from each working status.
_JOBS: dict[str, str] = {
    _Status.READING: IMPORT_PARSE_JOB,
    _Status.VALIDATING: IMPORT_VALIDATE_JOB,
    _Status.APPLYING: IMPORT_APPLY_JOB,
}
_DATA_GONE = "The data of this import was deleted. Upload the file again."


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


def queue_step(batch: ImportBatch, status: ImportBatch.Status) -> ImportBatch:
    """Move a locked batch to a working status and queue the job that does the work.

    The attempt number goes up each time. A job that was queued before then finds another number
    and stops, and the queue never confuses the new job with a finished one.

    Args:
        batch: The locked batch.
        status: ``reading``, ``validating`` or ``applying``.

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
        {"batch_id": str(batch.pk), "attempt": batch.attempt},
        dedupe_key=job_key(status, batch.pk, batch.attempt),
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
        ValidationError: If the kind cannot be imported, or the file or a field is refused.
    """
    _require_staff(actor)
    if kind not in KINDS:
        raise ValidationError({"kind": "This kind of file cannot be imported."})
    if identifies_by_address(login_provider):
        raise ValidationError(
            {
                "login_provider": (
                    "This sign-in identifies people by email address, which can be given to "
                    "someone else later. Set a subject attribute for it first."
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
        The mapping without the columns that are left out.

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
    return chosen


@transaction.atomic
def set_mapping(actor: User, batch: ImportBatch, mapping: Mapping[str, str]) -> ImportBatch:
    """Choose which column is which field, and queue the check of the rows.

    Args:
        actor: Campus staff member.
        batch: A batch whose columns were read.
        mapping: Column name to field. An empty field leaves the column out.

    Returns:
        The batch, now ``validating``.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If the batch is not waiting for this, or the mapping cannot be used.
    """
    _require_staff(actor)
    locked = locked_batch(batch.pk)
    if locked.status not in (_Status.UPLOADED, _Status.VALIDATED, _Status.FAILED):
        raise ValidationError("The columns of this import cannot be changed now.")
    _require_upload(locked)
    if not locked.headers:
        raise ValidationError("This file has not been read yet.")
    locked.mapping = _checked_mapping(locked, mapping)
    locked.validated_at = None
    return queue_step(locked, _Status.VALIDATING)


@transaction.atomic
def apply_batch(actor: User, batch: ImportBatch) -> ImportBatch:
    """Queue the import of the checked rows, or of the rest after a failed import.

    Args:
        actor: Campus staff member. The records are created in their name.
        batch: A validated batch, or one that failed while it was applied.

    Returns:
        The batch, now ``applying``.

    Raises:
        PermissionDenied: If the actor is not campus staff.
        ValidationError: If the rows were not checked, or were deleted.
    """
    _require_staff(actor)
    locked = locked_batch(batch.pk)
    if locked.status not in (_Status.VALIDATED, _Status.FAILED) or locked.validated_at is None:
        raise ValidationError("Check the rows of this import before you apply it.")
    if not locked.headers:
        raise ValidationError(_DATA_GONE)
    locked.applied_by = actor
    return queue_step(locked, _Status.APPLYING)


@transaction.atomic
def cancel_batch(actor: User, batch: ImportBatch) -> ImportBatch:
    """Stop an import that has not started writing, and delete its file.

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
    batch.finished_at = timezone.now()
    batch.save(update_fields=["status", "finished_at"])
    ImportUpload.objects.filter(pk=batch.pk).delete()
    changes: dict[str, Any] = {"kind": batch.kind, "source": batch.source_key}
    record("import.cancelled", batch, actor=actor, changes=changes)
