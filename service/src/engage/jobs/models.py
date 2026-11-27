"""Database models for the durable background job queue."""

from __future__ import annotations

import uuid

from django.db import models
from django.utils import timezone


class Job(models.Model):
    """Durable background job executed by the Engage worker."""

    class Status(models.TextChoices):
        """Execution lifecycle states for a background job."""

        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=64, db_index=True)
    payload = models.JSONField(default=dict)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.QUEUED,
    )
    not_before = models.DateTimeField(default=timezone.now, db_index=True)
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveIntegerField(default=5)
    last_error_code = models.CharField(max_length=64, blank=True, default="")
    claimed_at = models.DateTimeField(null=True, blank=True)
    claimed_by = models.CharField(max_length=128, blank=True, default="")
    dedupe_key = models.CharField(max_length=255, null=True, blank=True)  # noqa: DJ001
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("not_before", "created_at", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=["dedupe_key"],
                condition=models.Q(dedupe_key__isnull=False),
                name="jobs_job_dedupe_key_uniq",
            ),
        ]
        indexes = [
            models.Index(
                fields=("status", "not_before", "created_at"),
                name="jobs_job_status_due_idx",
            ),
            models.Index(
                fields=("status", "claimed_at"),
                name="jobs_job_status_claimed_idx",
            ),
        ]

    def __str__(self) -> str:
        """Return a safe summary string without payload contents."""
        return f"{self.kind} ({self.status}) [{self.id}]"
