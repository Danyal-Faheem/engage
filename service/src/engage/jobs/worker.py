"""Shared fair round-robin background worker loop across all Engage queues."""

from __future__ import annotations

import logging
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from django.core.management import call_command
from django.db import connections
from django.utils import timezone

from engage.badges.services import run_daily_badge_evaluation
from engage.connectors.models import SyncJob
from engage.connectors.services import (
    SyncResult,
    enqueue_due,
    fail_job_after_exception,
    reconcile_program_space,
    sync_course,
)
from engage.connectors.services import (
    claim_next_job as claim_next_sync_job,
)
from engage.events.services import expire_waitlist_offers, extend_event_series
from engage.lti.ags import process_next_ags_score_job, recover_hung_ags_score_jobs
from engage.notifications.services import (
    dispatch_due_reminders,
    process_next_outbound_email,
    recover_hung_outbound_emails,
)
from engage.organizations.services import (
    end_expired_officer_terms,
    lapse_clubs_without_renewal,
    open_renewal_window_if_due,
)
from engage.reports.services import roll_up_recent_days

from .services import process_next_job, recover_hung_jobs

logger = logging.getLogger(__name__)

_StepResult = TypeVar("_StepResult")

# The worker's liveness file. The loop touches it at the top of each iteration and after each
# item, and the Compose / Tutor worker healthcheck reads its age.
WORKER_HEARTBEAT_PATH = "/tmp/engage-worker-heartbeat"
DEFAULT_ROUND_BUDGET = 10


@dataclass
class DrainCounts:
    """Per-queue processed item counts and failure count from a worker drain pass.

    Attributes:
        sync: Sync jobs processed.
        ags: AGS score jobs processed.
        jobs: Generic background jobs processed.
        email: Outbound emails processed.
        failures: Queue turns or recovery steps that raised an unexpected exception.
    """

    sync: int = 0
    ags: int = 0
    jobs: int = 0
    email: int = 0
    failures: int = 0


def touch_heartbeat(path: str | Path = WORKER_HEARTBEAT_PATH) -> None:
    """Record that the worker loop is alive by touching the heartbeat file.

    A failed write is logged and not raised. The healthcheck then reports the worker as
    unhealthy, and the loop keeps running.

    Args:
        path: Filesystem path of the heartbeat file.
    """
    try:
        Path(path).touch()
    except OSError:
        logger.warning("Could not write the worker heartbeat file %s", path)


def detail_suffix(result: SyncResult) -> str:
    """Return the failure detail as a parenthesised suffix for a log line.

    Args:
        result: Outcome of a sync run.

    Returns:
        " (detail)" when the run recorded a detail, otherwise an empty string.
    """
    return f" ({result.error_detail})" if result.error_detail else ""


def execute_sync_job(
    job: SyncJob,
    *,
    allow_shrink: bool = False,
    output_fn: Callable[[str, bool], None] | None = None,
    reconcile_fn: Callable[[Any], Any] | None = None,
) -> None:
    """Execute a claimed ``SyncJob`` according to its target type.

    Args:
        job: Claimed ``SyncJob`` in ``RUNNING`` state.
        allow_shrink: Whether to bypass shrink guard.
        output_fn: Optional callback receiving ``(message, is_error)``.
        reconcile_fn: Optional override for ``reconcile_program_space``.
    """

    def emit(message: str, *, is_error: bool = False) -> None:
        if output_fn is not None:
            output_fn(message, is_error)

    if job.course:
        result = sync_course(job, allow_shrink=allow_shrink)
        if result.status == "succeeded":
            emit(
                f"Job {job.id} for course {job.course.external_id} succeeded: {result.counters}",
                is_error=False,
            )
        else:
            emit(
                f"Job {job.id} for course {job.course.external_id} "
                f"failed [{result.error_code}]{detail_suffix(result)}: {result.counters}",
                is_error=True,
            )
        return

    if job.program:
        program_reconcile = reconcile_fn or reconcile_program_space
        try:
            program_reconcile(job.program)
        except Exception as exc:
            failed = fail_job_after_exception(job, "apply_error", exc)
            emit(
                f"Job {job.id} for program {job.program.name} {failed.status} "
                f"[{failed.error_code}]{detail_suffix(failed)}.",
                is_error=True,
            )
            return
        job.status = SyncJob.Status.SUCCEEDED
        job.finished_at = timezone.now()
        job.save(update_fields=["status", "finished_at"])
        emit(f"Job {job.id} for program {job.program.name} succeeded.", is_error=False)
        return

    # A job with no course and no program is the catalogue job: discover courses and, for
    # connectors that mirror them, sync site groups. sync_course owns both steps.
    try:
        result = sync_course(job, allow_shrink=allow_shrink)
    except Exception as exc:
        failed = fail_job_after_exception(job, "upstream_error", exc)
        emit(
            f"Job {job.id} for catalogue for {job.connector.name} {failed.status} "
            f"[{failed.error_code}]{detail_suffix(failed)}.",
            is_error=True,
        )
        return
    detail = f" [{result.error_code}]" if result.error_code else ""
    message = (
        f"Job {job.id} catalogue for {job.connector.name} {result.status}{detail}: "
        f"{result.counters}"
    )
    emit(message, is_error=result.status != "succeeded")


def _log_unexpected(label: str, exc: Exception) -> None:
    """Log an unexpected worker failure by exception class, without its message.

    Exception messages can carry URLs and recipient addresses, so the ERROR line names only the
    class. The traceback, which includes the message, is logged at DEBUG.

    Args:
        label: Queue or recovery step name for the log line.
        exc: The exception that was raised.
    """
    logger.error("Worker %s failed (%s)", label, type(exc).__name__)
    logger.debug("Worker %s traceback", label, exc_info=exc)


def _run_step(
    label: str, step: Callable[[], _StepResult], counts: DrainCounts | None
) -> _StepResult | None:
    """Run one recovery or enqueue step, logging and skipping it if it raises.

    Args:
        label: Step name for the log line.
        step: Zero-argument callable to run.
        counts: Optional counts whose ``failures`` grows by one when the step raises.

    Returns:
        The step's result, or None if it raised.
    """
    try:
        return step()
    except Exception as exc:
        _log_unexpected(label, exc)
        _close_unusable_connections()
        if counts is not None:
            counts.failures += 1
        return None


def recover_and_enqueue(counts: DrainCounts | None = None) -> list[SyncJob]:
    """Recover hung items, enqueue due sync jobs, send reminders, expire offers and extend series.

    Officer seats whose term has ended are also ended here. The renewal window of the current term
    opens once, and clubs that did not renew after their grace period become inactive. Badge rules
    are evaluated once per campus day.

    Each step is isolated: a step that raises is logged and skipped, and the remaining steps
    still run. Reminders and offer expiry are checked on every loop. Each one is a short indexed
    query. A dispatch row makes a reminder go out once even when several workers run, and an
    expired offer is cancelled under the event lock, so a repeat run does nothing.

    Args:
        counts: Optional counts whose ``failures`` grows by one for each step that raises.

    Returns:
        List of newly enqueued ``SyncJob`` rows, empty when enqueueing raised.
    """
    _run_step("recover_hung_jobs", recover_hung_jobs, counts)
    _run_step("recover_hung_outbound_emails", recover_hung_outbound_emails, counts)
    _run_step("recover_hung_ags_score_jobs", recover_hung_ags_score_jobs, counts)
    enqueued = _run_step("enqueue_due", enqueue_due, counts)
    _run_step("dispatch_due_reminders", dispatch_due_reminders, counts)
    _run_step("expire_waitlist_offers", expire_waitlist_offers, counts)
    _run_step("extend_event_series", extend_event_series, counts)
    _run_step("end_expired_officer_terms", end_expired_officer_terms, counts)
    _run_step("open_renewal_window_if_due", open_renewal_window_if_due, counts)
    _run_step("lapse_clubs_without_renewal", lapse_clubs_without_renewal, counts)
    _run_step("roll_up_recent_days", roll_up_recent_days, counts)
    _run_step("evaluate_badges_daily", run_daily_badge_evaluation, counts)
    return enqueued if enqueued is not None else []


def _drain_queue(
    queue: str,
    process_next: Callable[[], object | None],
    *,
    budget_per_round: int,
    should_stop: Callable[[], bool],
    on_item: Callable[[], None] | None,
) -> tuple[int, int]:
    """Process up to ``budget_per_round`` items from one queue, isolating its failures.

    An unexpected exception ends this queue's turn for the round. It is logged, unusable
    connections are closed, and the caller moves on to the next queue. ``KeyboardInterrupt``
    and ``SystemExit`` are not ``Exception`` subclasses, so they still propagate.

    Args:
        queue: Queue name for the log line.
        process_next: Claims and processes one item, returning None when the queue is empty.
        budget_per_round: Maximum items pulled from this queue in one round.
        should_stop: Predicate checked before each item.
        on_item: Optional callback invoked after each processed item.

    Returns:
        ``(processed, failures)`` for this turn, where ``failures`` is 0 or 1.
    """
    processed = 0
    for _ in range(budget_per_round):
        if should_stop():
            break
        try:
            item = process_next()
        except Exception as exc:
            _log_unexpected(queue, exc)
            _close_unusable_connections()
            return processed, 1
        if item is None:
            break
        processed += 1
        if on_item is not None:
            on_item()
    return processed, 0


def drain_all_queues(
    worker_id: str,
    *,
    budget_per_round: int = DEFAULT_ROUND_BUDGET,
    sync_executor: Callable[[SyncJob], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    on_item: Callable[[], None] | None = None,
) -> DrainCounts:
    """Drain Sync, AGS, generic Job, and OutboundEmail queues in fair round-robin rounds.

    Each round processes up to ``budget_per_round`` items from each queue before rotating to
    the next queue, repeating until a full round processes zero items or ``should_stop()``
    returns True. A queue that raises an unexpected exception is logged and skipped for the rest
    of that round, so the other queues still run.

    Args:
        worker_id: Identifier of the claiming worker.
        budget_per_round: Maximum items pulled per queue in a single round.
        sync_executor: Callable executing a claimed ``SyncJob``.
        should_stop: Optional predicate checked before each item.
        on_item: Optional callback invoked after each processed item (e.g. touch heartbeat).

    Returns:
        ``DrainCounts`` summarizing items processed per queue and queue failures.
    """
    counts = DrainCounts()
    stop = should_stop or (lambda: False)
    run_sync = sync_executor or execute_sync_job

    def claim_and_run_sync() -> object | None:
        claimed_sync = claim_next_sync_job(worker_id)
        if claimed_sync is None:
            return None
        run_sync(claimed_sync)
        return claimed_sync

    def drain(queue: str, process_next: Callable[[], object | None]) -> int:
        processed, failed = _drain_queue(
            queue,
            process_next,
            budget_per_round=budget_per_round,
            should_stop=stop,
            on_item=on_item,
        )
        counts.failures += failed
        return processed

    while not stop():
        round_processed = 0

        step = drain("sync queue", claim_and_run_sync)
        counts.sync += step
        round_processed += step

        step = drain("AGS queue", process_next_ags_score_job)
        counts.ags += step
        round_processed += step

        step = drain("jobs queue", lambda: process_next_job(worker_id))
        counts.jobs += step
        round_processed += step

        step = drain("email queue", lambda: process_next_outbound_email(worker_id))
        counts.email += step
        round_processed += step

        if round_processed == 0:
            break

    return counts


def _close_unusable_connections() -> None:
    """Close stale or errored database connections outside active transactions."""
    for conn in connections.all(initialized_only=True):
        if not conn.in_atomic_block:
            conn.close_if_unusable_or_obsolete()


def run_worker_loop(
    worker_id: str,
    *,
    interval: int = 30,
    purge_interval: int = 3600,
    budget_per_round: int = DEFAULT_ROUND_BUDGET,
    sync_executor: Callable[[SyncJob], None] | None = None,
    heartbeat_fn: Callable[[], None] | None = None,
    on_signal: Callable[[int], None] | None = None,
    on_start: Callable[[], None] | None = None,
    on_stop: Callable[[], None] | None = None,
) -> None:
    """Run the long-lived polling worker loop with graceful shutdown and periodic purge.

    Args:
        worker_id: Identifier of the worker instance.
        interval: Polling sleep interval in seconds when idle.
        purge_interval: Seconds between ``engage_purge_expired`` runs (0 disables purge).
        budget_per_round: Fair round-robin per-queue cap per round.
        sync_executor: Callable executing a claimed ``SyncJob``.
        heartbeat_fn: Callable touching the worker heartbeat file.
        on_signal: Optional callback notified with signal number on SIGTERM/SIGINT/SIGQUIT.
        on_start: Optional callback notified once signal handlers are installed.
        on_stop: Optional callback notified when the loop exits cleanly.
    """
    running = True
    beat = heartbeat_fn or touch_heartbeat

    def handle_shutdown(signum: int, frame: Any) -> None:
        nonlocal running
        if on_signal is not None:
            on_signal(signum)
        running = False

    old_term = signal.signal(signal.SIGTERM, handle_shutdown)
    old_int = signal.signal(signal.SIGINT, handle_shutdown)
    old_quit = (
        signal.signal(signal.SIGQUIT, handle_shutdown) if hasattr(signal, "SIGQUIT") else None
    )
    last_purge_at = time.monotonic()

    try:
        if on_start is not None:
            on_start()
        beat()

        while running:
            try:
                _close_unusable_connections()
                recover_and_enqueue()
                beat()
                drain_all_queues(
                    worker_id,
                    budget_per_round=budget_per_round,
                    sync_executor=sync_executor,
                    should_stop=lambda: not running,
                    on_item=beat,
                )
            except Exception as exc:
                _log_unexpected("loop iteration", exc)
                _close_unusable_connections()

            if running and purge_interval > 0:
                now_mono = time.monotonic()
                if now_mono - last_purge_at >= purge_interval:
                    last_purge_at = now_mono
                    try:
                        _close_unusable_connections()
                        call_command("engage_purge_expired")
                    except Exception as exc:
                        _log_unexpected("engage_purge_expired", exc)
                        _close_unusable_connections()

            for _ in range(interval):
                if not running:
                    break
                time.sleep(1)

        if on_stop is not None:
            on_stop()
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)
        if old_quit is not None:
            signal.signal(signal.SIGQUIT, old_quit)
