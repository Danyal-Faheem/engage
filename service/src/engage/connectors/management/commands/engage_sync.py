"""Management command to run connector synchronizations or background sync worker."""

from __future__ import annotations

import logging
import signal
import time
import uuid
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from engage.connectors.adapters import Capability, get_adapter
from engage.connectors.models import Connector, Course, SyncJob
from engage.connectors.services import (
    SyncResult,
    claim_next_job,
    discover_courses,
    enqueue_due,
    fail_job_after_exception,
    reconcile_program_space,
    sync_course,
)

logger = logging.getLogger(__name__)

# The worker's liveness file. The loop touches it at the top of each iteration and after each
# job, and the Tutor worker healthcheck reads its age. tutor-plugin's worker patch names the same
# path, so change both together.
WORKER_HEARTBEAT_PATH = "/tmp/engage-worker-heartbeat"


def _touch_heartbeat() -> None:
    """Record that the worker loop is alive by touching the heartbeat file.

    A failed write is logged and not raised. The healthcheck then reports the worker as
    unhealthy, and the loop keeps running.
    """
    try:
        Path(WORKER_HEARTBEAT_PATH).touch()
    except OSError:
        logger.warning("Could not write the worker heartbeat file %s", WORKER_HEARTBEAT_PATH)


def _detail_suffix(result: SyncResult) -> str:
    """Return the failure detail as a parenthesised suffix for a log line.

    Args:
        result: Outcome of a sync run.

    Returns:
        " (detail)" when the run recorded a detail, otherwise an empty string.
    """
    return f" ({result.error_detail})" if result.error_detail else ""


class Command(BaseCommand):
    """Synchronize course mirror records and manage sync jobs."""

    help = "Run connector synchronizations, queue scheduled jobs, or run sync worker."

    def add_arguments(self, parser: CommandParser) -> None:
        """Register CLI options."""
        parser.add_argument(
            "--once",
            action="store_true",
            default=False,
            help="Enqueue due jobs and drain all queued jobs sequentially, then exit.",
        )
        parser.add_argument(
            "--loop",
            action="store_true",
            default=False,
            help="Run long-running worker polling for queued jobs.",
        )
        parser.add_argument(
            "--interval",
            type=int,
            default=30,
            help="Polling interval in seconds for --loop mode (default: 30).",
        )
        parser.add_argument(
            "--course",
            type=str,
            default=None,
            help="Course UUID to synchronize immediately.",
        )
        parser.add_argument(
            "--allow-shrink",
            action="store_true",
            default=False,
            help="Bypass the shrink and empty-roster guards when synchronizing with --course.",
        )
        parser.add_argument(
            "--connector",
            type=str,
            default=None,
            help="Connector UUID for discovery.",
        )
        parser.add_argument(
            "--discover",
            action="store_true",
            default=False,
            help="Discover courses from upstream catalogue for designated connector.",
        )

    def _write_job_failure(self, job: SyncJob, target: str, result: SyncResult) -> None:
        """Report a program or discovery job that raised, as the course path reports its failures.

        Args:
            job: The job that failed.
            target: What the job was for, such as "program Pathway" or "discovery for LMS".
            result: The failure recorded by fail_job_after_exception.
        """
        self.stdout.write(
            self.style.ERROR(
                f"Job {job.id} for {target} {result.status} "
                f"[{result.error_code}]{_detail_suffix(result)}."
            )
        )

    def _execute_job(self, job: SyncJob, *, allow_shrink: bool = False) -> None:
        """Execute a claimed sync job according to its target type.

        Args:
            job: Claimed SyncJob in RUNNING state.
            allow_shrink: Whether to bypass shrink guard.
        """
        if job.course:
            result = sync_course(job, allow_shrink=allow_shrink)
            if result.status == "succeeded":
                self.stdout.write(
                    self.style.SUCCESS(
                        f"Job {job.id} for course {job.course.external_id} "
                        f"succeeded: {result.counters}"
                    )
                )
            else:
                self.stdout.write(
                    self.style.ERROR(
                        f"Job {job.id} for course {job.course.external_id} "
                        f"failed [{result.error_code}]{_detail_suffix(result)}: "
                        f"{result.counters}"
                    )
                )
        elif job.program:
            try:
                reconcile_program_space(job.program)
            except Exception as exc:
                failed = fail_job_after_exception(job, "apply_error", exc)
                self._write_job_failure(job, f"program {job.program.name}", failed)
                return
            job.status = SyncJob.Status.SUCCEEDED
            job.finished_at = timezone.now()
            job.save(update_fields=["status", "finished_at"])
            self.stdout.write(
                self.style.SUCCESS(f"Job {job.id} for program {job.program.name} succeeded.")
            )
        elif Capability.SITE_GROUPS in get_adapter(job.connector).capabilities():
            # A catalogue job for an LMS with site groups (Moodle cohorts) must mirror them too;
            # sync_course owns that path, together with the job bookkeeping.
            result = sync_course(job, allow_shrink=allow_shrink)
            if result.status == "succeeded":
                name = job.connector.name
                self.stdout.write(
                    self.style.SUCCESS(f"Job {job.id} catalogue for {name} succeeded.")
                )
            else:
                self._write_job_failure(job, f"catalogue for {job.connector.name}", result)
        else:
            # A job with no course and no program is the catalogue job: discover courses and, for
            # connectors that mirror them, sync site groups. sync_course owns both steps.
            try:
                result = sync_course(job, allow_shrink=allow_shrink)
            except Exception as exc:
                failed = fail_job_after_exception(job, "upstream_error", exc)
                self._write_job_failure(job, f"catalogue for {job.connector.name}", failed)
                return
            detail = f" [{result.error_code}]" if result.error_code else ""
            message = (
                f"Job {job.id} catalogue for {job.connector.name} {result.status}{detail}: "
                f"{result.counters}"
            )
            self.stdout.write(
                self.style.SUCCESS(message)
                if result.status == "succeeded"
                else self.style.ERROR(message)
            )

    def handle(self, *args: Any, **options: Any) -> None:
        """Execute synchronization command based on provided options.

        Args:
            *args: Positional command arguments.
            **options: Keyword options from CLI parser.
        """
        course_id: str | None = options.get("course")
        connector_id: str | None = options.get("connector")
        discover: bool = bool(options.get("discover", False))
        once: bool = bool(options.get("once", False))
        loop: bool = bool(options.get("loop", False))
        allow_shrink: bool = bool(options.get("allow_shrink", False))
        interval: int = int(options.get("interval", 30))

        if discover:
            if not connector_id:
                raise CommandError("--discover requires --connector <uuid>.")
            try:
                connector = Connector.objects.get(id=connector_id)
            except (Connector.DoesNotExist, ValueError) as exc:
                raise CommandError(f"Connector {connector_id} not found.") from exc
            courses = discover_courses(connector)
            self.stdout.write(
                self.style.SUCCESS(
                    f"Discovered {len(courses)} course(s) for connector '{connector.name}'."
                )
            )
            return

        if course_id:
            try:
                course = Course.objects.select_related("connector").get(id=course_id)
            except (Course.DoesNotExist, ValueError) as exc:
                raise CommandError(f"Course {course_id} not found.") from exc

            job = SyncJob.objects.create(
                connector=course.connector,
                course=course,
                reason=SyncJob.Reason.MANUAL,
                status=SyncJob.Status.RUNNING,
                claimed_at=timezone.now(),
            )
            result = sync_course(job, allow_shrink=allow_shrink)
            if result.status == "succeeded":
                self.stdout.write(
                    self.style.SUCCESS(
                        f"Course {course.external_id} synced successfully: {result.counters}"
                    )
                )
            else:
                self.stdout.write(
                    self.style.ERROR(
                        f"Course {course.external_id} sync failed "
                        f"[{result.error_code}]{_detail_suffix(result)}: "
                        f"{result.counters}"
                    )
                )
                raise CommandError(
                    f"Course sync failed with error: {result.error_code}{_detail_suffix(result)}"
                )
            return

        if once:
            enqueued = enqueue_due()
            self.stdout.write(f"Enqueued {len(enqueued)} scheduled job(s).")
            worker_id = f"worker-once-{uuid.uuid4().hex[:8]}"
            drained_count = 0
            while True:
                claimed = claim_next_job(worker_id)
                if not claimed:
                    break
                self._execute_job(claimed)
                drained_count += 1
            self.stdout.write(
                self.style.SUCCESS(f"Execution complete. Drained {drained_count} job(s).")
            )
            return

        if loop:
            worker_id = f"worker-loop-{uuid.uuid4().hex[:8]}"
            running = True

            def handle_shutdown(signum: int, frame: Any) -> None:
                nonlocal running
                self.stdout.write(
                    self.style.WARNING(
                        f"\nSignal {signum} received; "
                        "shutting down worker gracefully after current job..."
                    )
                )
                running = False

            signal.signal(signal.SIGTERM, handle_shutdown)
            signal.signal(signal.SIGINT, handle_shutdown)

            self.stdout.write(
                self.style.SUCCESS(
                    f"Sync worker {worker_id} started (polling interval: {interval}s)."
                )
            )

            while running:
                _touch_heartbeat()
                try:
                    enqueue_due()
                    while running:
                        claimed = claim_next_job(worker_id)
                        if not claimed:
                            break
                        self._execute_job(claimed)
                        _touch_heartbeat()
                except Exception:
                    logger.exception("Error in sync worker loop iteration")

                for _ in range(interval):
                    if not running:
                        break
                    time.sleep(1)

            self.stdout.write("Sync worker stopped.")
            return

        raise CommandError("Please specify --once, --loop, --course <uuid>, or --discover.")
