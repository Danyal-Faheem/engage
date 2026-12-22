"""AppConfig for the engage.health app."""

from __future__ import annotations

from django.apps import AppConfig


class HealthConfig(AppConfig):
    """Configuration for the checks of this install and its first-run checklist."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.health"
    label = "health"
    verbose_name = "Setup health"

    def ready(self) -> None:
        """Register the job that tests the connections, for web and worker."""
        from engage.jobs.services import register_handler

        from .services import HEALTH_NETWORK_JOB, close_failed_network_run, run_network_checks

        register_handler(
            HEALTH_NETWORK_JOB, run_network_checks, on_final_failure=close_failed_network_run
        )
