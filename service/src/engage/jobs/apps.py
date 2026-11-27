"""AppConfig for the engage.jobs app."""

from __future__ import annotations

from django.apps import AppConfig


class JobsConfig(AppConfig):
    """Configuration for the durable background job queue."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.jobs"
    label = "jobs"
    verbose_name = "Jobs"
