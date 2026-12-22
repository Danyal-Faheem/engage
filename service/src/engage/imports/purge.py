"""Deleting the working data of imports: the files, the rows and the chosen columns.

It holds people's names, ids and addresses, and it is needed only while staff work on an import.
The batch itself stays, as the record of who imported what.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from engage.jobs.models import Job

from .jobs import fail_apply
from .models import ImportBatch, ImportRow, ImportUpload
from .services import cancel_locked, job_key, locked_batch

# Days that a file waits for staff. After that its import is cancelled and needs a new upload.
UPLOAD_RETENTION_DAYS = 7

_APPLYING = ImportBatch.Status.APPLYING


def purge_import_data(*, now: datetime, dry_run: bool = False) -> dict[str, int]:
    """Delete import data that is no longer needed. An import that is being applied is left alone.

    Args:
        now: The reference time.
        dry_run: When True, only count what would be deleted.

    Returns:
        The number of files and of rows, by model name.
    """
    keep_days: int = settings.ENGAGE_IMPORT_RETENTION_DAYS
    row_cutoff = now - timedelta(days=keep_days)
    old = ImportBatch.objects.filter(
        created_at__lte=now - timedelta(days=min(UPLOAD_RETENTION_DAYS, keep_days))
    ).exclude(status=_APPLYING)
    uploads = ImportUpload.objects.filter(batch__in=old)
    finished = ImportBatch.objects.filter(finished_at__lte=row_cutoff).filter(
        Exists(ImportRow.objects.filter(batch=OuterRef("pk"))) | ~Q(headers=[]) | ~Q(mapping={})
    )
    counts = {
        "ImportUpload": uploads.count(),
        "ImportRow": ImportRow.objects.filter(batch__in=finished).count(),
    }
    if dry_run:
        return counts

    _fail_lost_imports()
    for pk in list(old.filter(finished_at__isnull=True).values_list("pk", flat=True)):
        with transaction.atomic():
            batch = locked_batch(pk)
            if batch.finished_at is None and batch.status != _APPLYING:
                cancel_locked(batch, actor=None)
    uploads.delete()
    for pk in list(finished.values_list("pk", flat=True)):
        with transaction.atomic():
            batch = locked_batch(pk)
            # Staff can apply a failed import again at any moment, and then it needs its rows.
            if batch.finished_at is None:
                continue
            batch.rows.all().delete()
            batch.headers = []
            batch.mapping = {}
            batch.save(update_fields=["headers", "mapping"])
    return counts


def _fail_lost_imports() -> None:
    """Mark an import as failed when it says it is running and has no job.

    The job marks it as it fails, but not when the database was away at that moment. Nobody can
    cancel or repeat a running import, so it would stay as it is, with its rows, for good.
    """
    live = Job.objects.filter(status__in=[Job.Status.QUEUED, Job.Status.RUNNING])
    for pk, attempt in list(
        ImportBatch.objects.filter(status=_APPLYING).values_list("pk", "attempt")
    ):
        if not live.filter(dedupe_key=job_key(_APPLYING, pk, attempt)).exists():
            fail_apply({"batch_id": str(pk), "attempt": attempt})
