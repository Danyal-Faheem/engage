"""Queue health and lag inspection helpers for ``/healthz?detail=1``."""

from __future__ import annotations

from datetime import datetime
from typing import Any, TypedDict

from django.db.models import Count, Min, Q, QuerySet
from django.utils import timezone

from engage.connectors.models import SyncJob
from engage.lti.models import AgsScoreJob
from engage.notifications.models import OutboundEmail

from .models import Job


class QueueHealthSummary(TypedDict):
    """Status counts and oldest queued age for a single durable queue."""

    queued: int
    running: int
    failed: int
    oldest_queued_age_seconds: float | None


def _summarize_queue(
    queryset: QuerySet[Any],
    *,
    queued_status: str,
    running_status: str,
    failed_status: str,
    due_filter: Q,
    now: datetime,
) -> QueueHealthSummary:
    """Compute queued/running/failed counts and oldest due queued age in one aggregate query."""
    stats = queryset.aggregate(
        queued=Count("pk", filter=Q(status=queued_status)),
        running=Count("pk", filter=Q(status=running_status)),
        failed=Count("pk", filter=Q(status=failed_status)),
        oldest_queued=Min("created_at", filter=due_filter),
    )
    oldest: datetime | None = stats["oldest_queued"]
    oldest_age: float | None = None
    if oldest is not None:
        oldest_age = max(0.0, round((now - oldest).total_seconds(), 3))
    return {
        "queued": int(stats["queued"] or 0),
        "running": int(stats["running"] or 0),
        "failed": int(stats["failed"] or 0),
        "oldest_queued_age_seconds": oldest_age,
    }


def get_queue_health(*, now: datetime | None = None) -> dict[str, QueueHealthSummary]:
    """Return queue depth, active/failed counts, and oldest due queued age for all worker queues.

    Args:
        now: Optional reference timestamp.

    Returns:
        Mapping of queue key (``sync``, ``ags``, ``jobs``, ``email``) to its summary.
    """
    current_now = now or timezone.now()
    return {
        "sync": _summarize_queue(
            SyncJob.objects.all(),
            queued_status=SyncJob.Status.QUEUED,
            running_status=SyncJob.Status.RUNNING,
            failed_status=SyncJob.Status.FAILED,
            due_filter=Q(
                status=SyncJob.Status.QUEUED,
                not_before__lte=current_now,
                connector__enabled=True,
            ),
            now=current_now,
        ),
        "ags": _summarize_queue(
            AgsScoreJob.objects.all(),
            queued_status=AgsScoreJob.Status.QUEUED,
            running_status=AgsScoreJob.Status.RUNNING,
            failed_status=AgsScoreJob.Status.FAILED,
            due_filter=Q(status=AgsScoreJob.Status.QUEUED, not_before__lte=current_now),
            now=current_now,
        ),
        "jobs": _summarize_queue(
            Job.objects.all(),
            queued_status=Job.Status.QUEUED,
            running_status=Job.Status.RUNNING,
            failed_status=Job.Status.FAILED,
            due_filter=Q(status=Job.Status.QUEUED, not_before__lte=current_now),
            now=current_now,
        ),
        "email": _summarize_queue(
            OutboundEmail.objects.all(),
            queued_status=OutboundEmail.Status.QUEUED,
            running_status=OutboundEmail.Status.RUNNING,
            failed_status=OutboundEmail.Status.FAILED,
            due_filter=Q(status=OutboundEmail.Status.QUEUED, not_before__lte=current_now),
            now=current_now,
        ),
    }
