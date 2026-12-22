"""Database models for the setup page."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

RUN_STATES = ("waiting", "running", "finished")


class SetupAcknowledgement(models.Model):
    """A checklist item that Engage cannot check, marked as done by campus staff."""

    key = models.CharField(max_length=64, unique=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="setup_acknowledgements",
    )
    acknowledged_at = models.DateTimeField(default=timezone.now)
    note = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        ordering = ("key",)

    def __str__(self) -> str:
        """Return the key of the item. The note is left out, because staff can write anything."""
        return self.key


class HealthCheckRun(models.Model):
    """One run of the checks that send requests to the LMS, started from the setup page."""

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="health_check_runs",
    )
    created_at = models.DateTimeField(default=timezone.now)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # Rows as the API sends them. Only the browser texts are stored, never the command line's.
    results = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ("-id",)  # not by time, because a clock can be corrected

    def __str__(self) -> str:
        """Return when the run was asked for."""
        return f"Connection checks of {self.created_at:%Y-%m-%d %H:%M} UTC"

    @property
    def state(self) -> str:
        """Say how far the run is: one of ``RUN_STATES``."""
        if self.finished_at:
            return "finished"
        return "running" if self.started_at else "waiting"
