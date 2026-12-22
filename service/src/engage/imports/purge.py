"""Deleting what imports leave behind: their working data, and accounts that nobody ever used.

The working data is the files, the rows and the chosen columns. It holds people's names, ids and
addresses, and it is needed only while staff work on an import. The batch itself stays, as the
record of who imported what.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from engage.accounts.models import User
from engage.accounts.privacy import ACCOUNTS_PER_RUN, erase_user
from engage.identity.models import ProviderAccount
from engage.jobs.models import Job
from engage.lti.models import LTIIdentity
from engage.organizations.models import Membership

from .jobs import fail_apply
from .models import ImportBatch, ImportedPerson, ImportRow, ImportUpload
from .services import cancel_locked, job_key, locked_batch

logger = logging.getLogger("engage.imports")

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


def purge_unclaimed_accounts(*, now: datetime, dry_run: bool = False) -> dict[str, int]:
    """Erase imported accounts that nobody signed in to, and forget people who are gone.

    A person is gone when no file had them lately, or when their sign-in does not exist any more.
    An erasure deletes both, but it can miss a person who moves to another LTI registration of
    the same platform at that moment.

    The time counts from the last file that had the person. A club can lose an officer this way,
    also its last one, so the log names the club. An account that staff closed is left alone,
    because its person could sign in again without it.

    Args:
        now: The reference time.
        dry_run: When True, only count what would be erased and deleted.

    Returns:
        The number of accounts and of remembered people, by model name.
    """
    keep_days: int = settings.ENGAGE_IMPORT_UNCLAIMED_DAYS
    cutoff = now - timedelta(days=keep_days)
    unclaimed = User.objects.filter(
        unclaimed_since__lte=cutoff,
        last_login__isnull=True,
        is_active=True,
        is_staff=False,
        is_superuser=False,
    )
    has_sign_in = Exists(
        ProviderAccount.objects.filter(
            provider=OuterRef("login_provider"), external_user_id=OuterRef("subject")
        )
    ) | Exists(
        LTIIdentity.objects.filter(
            registration=OuterRef("lti_registration"), subject=OuterRef("subject")
        )
    )
    forgotten = ImportedPerson.objects.filter(Q(last_imported_at__lte=cutoff) | ~has_sign_in)
    counts = {"User": unclaimed.count(), "ImportedPerson": forgotten.count()}
    if dry_run:
        return counts

    counts["User"] = 0
    oldest = unclaimed.order_by("unclaimed_since").values_list("pk", flat=True)
    for pk in list(oldest[:ACCOUNTS_PER_RUN]):
        with transaction.atomic():
            # Since the list was made, the person can have signed in or been in another file.
            account = unclaimed.select_for_update(no_key=True).filter(pk=pk).first()
            if account is None:
                continue
            clubs = list(
                Membership.objects.filter(
                    user=account, role=Membership.Role.OFFICER, state=Membership.State.ACTIVE
                ).values_list("organization__slug", flat=True)
            )
            erase_user(account, reason="unclaimed", block_reimport=False)
        counts["User"] += 1
        for slug in clubs:
            logger.warning(
                "Club %s lost an officer: nobody signed in to the imported account. "
                "Appoint someone else.",
                slug,
            )
    forgotten.delete()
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
