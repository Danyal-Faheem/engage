"""Handler registry and durable lifecycle services for generic background jobs."""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from .models import Job

logger = logging.getLogger(__name__)

JobHandler = Callable[[dict[str, Any]], None]

HUNG_JOB_TIMEOUT = timedelta(minutes=30)

_HANDLERS: dict[str, JobHandler] = {}
_FINAL_FAILURE_HOOKS: dict[str, JobHandler] = {}


def register_handler(
    kind: str,
    fn: JobHandler,
    *,
    on_final_failure: JobHandler | None = None,
) -> None:
    """Register a callable handler for a background job kind.

    Args:
        kind: Non-empty job kind identifier (up to 64 characters).
        fn: Callable accepting a payload dictionary and returning None.
        on_final_failure: Optional callable given the payload once a job of this kind has failed
            for the last time. It runs after the failure is recorded, and an exception it raises
            is logged, never propagated.

    Raises:
        ValueError: If ``kind`` is empty or exceeds 64 characters.
    """
    if not kind or len(kind) > 64:
        raise ValueError("Job kind must be a non-empty string of at most 64 characters.")
    _HANDLERS[kind] = fn
    if on_final_failure is None:
        _FINAL_FAILURE_HOOKS.pop(kind, None)
    else:
        _FINAL_FAILURE_HOOKS[kind] = on_final_failure


def get_handler(kind: str) -> JobHandler | None:
    """Return the registered handler for ``kind``, or None if unregistered.

    Args:
        kind: Job kind identifier.

    Returns:
        Registered handler callable or None.
    """
    return _HANDLERS.get(kind)


def unregister_handler(kind: str) -> None:
    """Remove a registered handler for ``kind`` if present.

    Args:
        kind: Job kind identifier.
    """
    _HANDLERS.pop(kind, None)
    _FINAL_FAILURE_HOOKS.pop(kind, None)


def enqueue(
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    dedupe_key: str | None = None,
    not_before: datetime | None = None,
    max_attempts: int = 5,
) -> Job:
    """Persist a background job, idempotently returning an existing row on ``dedupe_key`` collision.

    Uses an inner savepoint so a ``dedupe_key`` conflict never poisons an outer caller transaction.

    Args:
        kind: Job kind identifier.
        payload: JSON-serializable payload dictionary.
        dedupe_key: Optional global deduplication key.
        not_before: Earliest timestamp the job may be claimed (defaults to now).
        max_attempts: Maximum execution attempts before terminal failure (>= 1).

    Returns:
        The newly created or existing ``Job`` instance.

    Raises:
        ValueError: If ``kind`` is invalid or ``max_attempts`` is less than 1.
    """
    if not kind or len(kind) > 64:
        raise ValueError("Job kind must be a non-empty string of at most 64 characters.")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1.")
    if dedupe_key is not None and (not dedupe_key or len(dedupe_key) > 255):
        raise ValueError("dedupe_key must be non-empty and at most 255 characters.")

    effective_not_before = not_before or timezone.now()
    job_payload = dict(payload) if payload is not None else {}

    try:
        with transaction.atomic():
            return Job.objects.create(
                kind=kind,
                payload=job_payload,
                not_before=effective_not_before,
                max_attempts=max_attempts,
                dedupe_key=dedupe_key,
            )
    except IntegrityError:
        if dedupe_key is None:
            raise
        existing = Job.objects.filter(dedupe_key=dedupe_key).first()
        if existing is None:
            raise
        return existing


def recover_hung_jobs(*, now: datetime | None = None) -> int:
    """Requeue or fail ``Job`` rows stuck in ``RUNNING`` for at least 30 minutes.

    A job that is failed here for good runs its kind's final-failure hook once the change commits,
    exactly as a job that fails in the worker does.

    Args:
        now: Optional reference timestamp.

    Returns:
        Number of hung jobs recovered or transitioned to ``FAILED``.
    """
    current_now = now or timezone.now()
    hung_cutoff = current_now - HUNG_JOB_TIMEOUT
    count = 0
    with transaction.atomic():
        hung_jobs = list(
            Job.objects.select_for_update()
            .filter(
                status=Job.Status.RUNNING,
                claimed_at__lte=hung_cutoff,
            )
            .order_by("claimed_at", "created_at", "pk")
        )
        for hung_job in hung_jobs:
            hung_job.attempts += 1
            hung_job.claimed_at = None
            hung_job.claimed_by = ""
            if hung_job.attempts >= hung_job.max_attempts:
                hung_job.status = Job.Status.FAILED
                hung_job.last_error_code = "hung_timeout"
                hung_job.finished_at = current_now
                hung_job.save(
                    update_fields=[
                        "status",
                        "attempts",
                        "last_error_code",
                        "finished_at",
                        "claimed_at",
                        "claimed_by",
                        "updated_at",
                    ]
                )
                transaction.on_commit(
                    functools.partial(
                        _run_final_failure_hook, hung_job.kind, dict(hung_job.payload)
                    )
                )
            else:
                hung_job.status = Job.Status.QUEUED
                hung_job.not_before = current_now
                hung_job.save(
                    update_fields=[
                        "status",
                        "attempts",
                        "not_before",
                        "claimed_at",
                        "claimed_by",
                        "updated_at",
                    ]
                )
            count += 1
    return count


def claim_next_job(worker_id: str, *, now: datetime | None = None) -> Job | None:
    """Claim the next due ``Job`` row under lock using ``SKIP LOCKED`` when supported.

    Args:
        worker_id: Identifier of the claiming worker.
        now: Optional reference timestamp.

    Returns:
        Claimed ``Job`` in ``RUNNING`` state, or None when no due job is available.
    """
    current_now = now or timezone.now()
    with transaction.atomic():
        qs = (
            Job.objects.select_for_update(skip_locked=True)
            if connection.features.has_select_for_update_skip_locked
            else Job.objects.select_for_update()
        )
        job = (
            qs.filter(
                status=Job.Status.QUEUED,
                not_before__lte=current_now,
            )
            .order_by("not_before", "created_at", "pk")
            .first()
        )
        if job is None:
            return None
        job.status = Job.Status.RUNNING
        job.claimed_at = current_now
        job.claimed_by = worker_id[:128]
        job.save(update_fields=["status", "claimed_at", "claimed_by", "updated_at"])
        return job


def _finalize_job_success(job: Job, worker_id: str, finish_now: datetime) -> Job | None:
    """Transition a claimed job to ``SUCCEEDED`` if the claim is still intact."""
    with transaction.atomic():
        locked = Job.objects.select_for_update().filter(pk=job.pk).first()
        if locked is None:
            return None
        if (
            locked.status != Job.Status.RUNNING
            or locked.claimed_at != job.claimed_at
            or locked.claimed_by != job.claimed_by
        ):
            return locked
        locked.status = Job.Status.SUCCEEDED
        locked.finished_at = finish_now
        locked.last_error_code = ""
        locked.claimed_at = None
        locked.claimed_by = ""
        locked.save(
            update_fields=[
                "status",
                "finished_at",
                "last_error_code",
                "claimed_at",
                "claimed_by",
                "updated_at",
            ]
        )
        return locked


def _finalize_job_failure(
    job: Job,
    error_code: str,
    finish_now: datetime,
    *,
    force_fail: bool = False,
) -> tuple[Job | None, bool]:
    """Increment attempts and either fail terminally or requeue with exponential backoff.

    Returns:
        The row, and True only when this call moved the job to ``FAILED``.
    """
    with transaction.atomic():
        locked = Job.objects.select_for_update().filter(pk=job.pk).first()
        if locked is None:
            return None, False
        if (
            locked.status != Job.Status.RUNNING
            or locked.claimed_at != job.claimed_at
            or locked.claimed_by != job.claimed_by
        ):
            return locked, False
        locked.attempts += 1
        locked.last_error_code = error_code[:64]
        locked.claimed_at = None
        locked.claimed_by = ""
        if force_fail or locked.attempts >= locked.max_attempts:
            locked.status = Job.Status.FAILED
            locked.finished_at = finish_now
            locked.save(
                update_fields=[
                    "status",
                    "attempts",
                    "last_error_code",
                    "finished_at",
                    "claimed_at",
                    "claimed_by",
                    "updated_at",
                ]
            )
            return locked, True
        backoff = timedelta(seconds=min(30 * (2 ** (locked.attempts - 1)), 3600))
        locked.status = Job.Status.QUEUED
        locked.not_before = finish_now + backoff
        locked.save(
            update_fields=[
                "status",
                "attempts",
                "last_error_code",
                "not_before",
                "claimed_at",
                "claimed_by",
                "updated_at",
            ]
        )
        return locked, False


def run_pending_jobs(worker_id: str = "engage-cli", *, max_jobs: int = 1000) -> int:
    """Process due jobs until none are left, or until ``max_jobs`` have run.

    The demo seed and tests use this to deliver queued fan-out without a running worker.

    Args:
        worker_id: Identifier recorded as the claiming worker.
        max_jobs: Upper bound on jobs processed by this call.

    Returns:
        Number of jobs processed, whatever their final state.
    """
    processed = 0
    while processed < max_jobs and process_next_job(worker_id) is not None:
        processed += 1
    return processed


def process_next_job(worker_id: str, *, now: datetime | None = None) -> Job | None:
    """Claim and execute the next due ``Job`` outside row locks.

    Args:
        worker_id: Identifier of the processing worker.
        now: Optional reference timestamp.

    Returns:
        Processed ``Job`` instance after state transition, or None if the queue was empty.
    """
    current_now = now or timezone.now()
    job = claim_next_job(worker_id, now=current_now)
    if job is None:
        return None

    handler = get_handler(job.kind)
    if handler is None:
        logger.error("No handler registered for job %s (kind=%s)", job.pk, job.kind)
        failed, _ = _finalize_job_failure(
            job,
            "unknown_kind",
            now or timezone.now(),
            force_fail=True,
        )
        return failed

    try:
        handler(dict(job.payload))
    except Exception as exc:
        logger.warning("Job %s (kind=%s) failed (%s)", job.pk, job.kind, type(exc).__name__)
        failed, became_final = _finalize_job_failure(job, type(exc).__name__, now or timezone.now())
        if became_final:
            _run_final_failure_hook(job.kind, dict(job.payload))
        return failed

    return _finalize_job_success(job, worker_id, now or timezone.now())


def _run_final_failure_hook(kind: str, payload: dict[str, Any]) -> None:
    """Run the kind's final-failure hook, logging rather than raising any error it has.

    Args:
        kind: Job kind that has just failed for the last time.
        payload: The payload the failed job was run with.
    """
    hook = _FINAL_FAILURE_HOOKS.get(kind)
    if hook is None:
        return
    try:
        hook(payload)
    except Exception as exc:
        logger.warning("Final-failure hook for job kind %s failed (%s)", kind, type(exc).__name__)
