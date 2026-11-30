"""Management command to run connector synchronizations or background sync worker."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from engage.connectors.models import Connector, Course, SyncJob
from engage.connectors.services import (
    SyncResult,
    discover_courses,
    reconcile_program_space,
    sync_course,
)
from engage.jobs.worker import (
    DrainCounts,
    drain_all_queues,
    execute_sync_job,
    recover_and_enqueue,
    run_worker_loop,
    touch_heartbeat,
)

logger = logging.getLogger(__name__)

# The worker's liveness file. The loop touches it at the top of each iteration and after each
# job, and the Tutor worker healthcheck reads its age. tutor-plugin's worker patch names the same
# path, so change both together.
WORKER_HEARTBEAT_PATH = "/tmp/engage-worker-heartbeat"


def _touch_heartbeat() -> None:
    """Record that the worker loop is alive by touching the heartbeat file."""
    touch_heartbeat(WORKER_HEARTBEAT_PATH)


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
            "--purge-interval",
            type=int,
            default=3600,
            help="Seconds between engage_purge_expired runs in --loop mode (0 disables).",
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

    def _emit_output(self, message: str, is_error: bool) -> None:
        """Write styled status output to command stdout."""
        self.stdout.write(self.style.ERROR(message) if is_error else self.style.SUCCESS(message))

    def _execute_job(self, job: SyncJob, *, allow_shrink: bool = False) -> None:
        """Execute a claimed sync job according to its target type.

        Args:
            job: Claimed SyncJob in RUNNING state.
            allow_shrink: Whether to bypass shrink guard.
        """
        execute_sync_job(
            job,
            allow_shrink=allow_shrink,
            output_fn=self._emit_output,
            reconcile_fn=reconcile_program_space,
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
        purge_interval: int = int(options.get("purge_interval", 3600))

        if interval < 1:
            raise CommandError("--interval must be at least 1.")
        if purge_interval < 0:
            raise CommandError("--purge-interval must be 0 or greater.")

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
            recovery = DrainCounts()
            enqueued = recover_and_enqueue(recovery)
            self.stdout.write(f"Enqueued {len(enqueued)} scheduled job(s).")
            worker_id = f"worker-once-{uuid.uuid4().hex[:8]}"
            counts = drain_all_queues(worker_id, sync_executor=self._execute_job)
            self.stdout.write(
                self.style.SUCCESS(f"Execution complete. Drained {counts.sync} job(s).")
            )
            if counts.ags:
                self.stdout.write(self.style.SUCCESS(f"Drained {counts.ags} AGS score job(s)."))
            if counts.jobs:
                self.stdout.write(self.style.SUCCESS(f"Drained {counts.jobs} background job(s)."))
            if counts.email:
                self.stdout.write(self.style.SUCCESS(f"Drained {counts.email} outbound email(s)."))
            failures = recovery.failures + counts.failures
            if failures:
                raise CommandError(
                    f"{failures} worker step(s) failed after draining; see the error lines in "
                    "the log."
                )
            return

        if loop:
            worker_id = f"worker-loop-{uuid.uuid4().hex[:8]}"
            run_worker_loop(
                worker_id,
                interval=interval,
                purge_interval=purge_interval,
                sync_executor=self._execute_job,
                heartbeat_fn=_touch_heartbeat,
                on_signal=lambda signum: self.stdout.write(
                    self.style.WARNING(
                        f"\nSignal {signum} received; "
                        "shutting down worker gracefully after current job..."
                    )
                ),
                on_start=lambda: self.stdout.write(
                    self.style.SUCCESS(
                        f"Sync worker {worker_id} started (polling interval: {interval}s)."
                    )
                ),
                on_stop=lambda: self.stdout.write("Sync worker stopped."),
            )
            return

        raise CommandError("Please specify --once, --loop, --course <uuid>, or --discover.")
