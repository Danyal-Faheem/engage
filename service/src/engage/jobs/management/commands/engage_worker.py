"""Unified Engage background worker management command."""

from __future__ import annotations

import uuid
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from engage.jobs import worker as worker_module

WORKER_HEARTBEAT_PATH = worker_module.WORKER_HEARTBEAT_PATH


def _touch_heartbeat() -> None:
    """Touch the active worker heartbeat file path."""
    path = (
        WORKER_HEARTBEAT_PATH
        if WORKER_HEARTBEAT_PATH != worker_module.WORKER_HEARTBEAT_PATH
        else worker_module.WORKER_HEARTBEAT_PATH
    )
    worker_module.touch_heartbeat(path)


class Command(BaseCommand):
    """Run the unified Engage background worker across all durable queues."""

    help = "Run the Engage background worker (--once or --loop) across Sync, AGS, Job, and Email."

    def add_arguments(self, parser: CommandParser) -> None:
        """Register CLI flags for one-shot or continuous worker execution."""
        parser.add_argument(
            "--once",
            action="store_true",
            default=False,
            help="Recover hung jobs, enqueue due syncs, drain all queues once, and exit.",
        )
        parser.add_argument(
            "--loop",
            action="store_true",
            default=False,
            help="Run long-lived worker polling all queues.",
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

    def _emit_sync_output(self, message: str, is_error: bool) -> None:
        """Write sync job output lines to command stdout."""
        self.stdout.write(self.style.ERROR(message) if is_error else self.style.SUCCESS(message))

    def handle(self, *args: Any, **options: Any) -> None:
        """Execute the worker in --once or --loop mode."""
        once: bool = bool(options.get("once", False))
        loop: bool = bool(options.get("loop", False))
        interval: int = int(options.get("interval", 30))
        purge_interval: int = int(options.get("purge_interval", 3600))

        if interval < 1:
            raise CommandError("--interval must be at least 1.")
        if purge_interval < 0:
            raise CommandError("--purge-interval must be 0 or greater.")
        if once and loop:
            raise CommandError("Specify either --once or --loop, not both.")
        if not once and not loop:
            raise CommandError("Please specify --once or --loop.")

        if once:
            recovery = worker_module.DrainCounts()
            enqueued = worker_module.recover_and_enqueue(recovery)
            self.stdout.write(f"Enqueued {len(enqueued)} scheduled sync job(s).")
            worker_id = f"worker-once-{uuid.uuid4().hex[:8]}"
            counts = worker_module.drain_all_queues(
                worker_id,
                sync_executor=lambda job: worker_module.execute_sync_job(
                    job, output_fn=self._emit_sync_output
                ),
            )
            self.stdout.write(
                self.style.SUCCESS(
                    f"Execution complete. Drained {counts.sync} sync, {counts.ags} AGS, "
                    f"{counts.jobs} job(s), {counts.email} email(s)."
                )
            )
            failures = recovery.failures + counts.failures
            if failures:
                raise CommandError(
                    f"{failures} worker step(s) failed after draining; see the error lines in "
                    "the log."
                )
            return

        worker_id = f"worker-loop-{uuid.uuid4().hex[:8]}"
        worker_module.run_worker_loop(
            worker_id,
            interval=interval,
            purge_interval=purge_interval,
            sync_executor=lambda job: worker_module.execute_sync_job(
                job, output_fn=self._emit_sync_output
            ),
            heartbeat_fn=_touch_heartbeat,
            on_signal=lambda signum: self.stdout.write(
                self.style.WARNING(
                    f"\nSignal {signum} received; "
                    "shutting down worker gracefully after current job..."
                )
            ),
            on_start=lambda: self.stdout.write(
                self.style.SUCCESS(
                    f"Engage worker {worker_id} started (polling interval: {interval}s)."
                )
            ),
            on_stop=lambda: self.stdout.write("Engage worker stopped."),
        )
