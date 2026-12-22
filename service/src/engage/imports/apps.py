"""AppConfig for the engage.imports app."""

from __future__ import annotations

from django.apps import AppConfig


class ImportsConfig(AppConfig):
    """Configuration for file imports from another system."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.imports"
    verbose_name = "Imports"

    def ready(self) -> None:
        """Register the jobs that read, check and apply a file."""
        from engage.jobs.services import register_handler

        from . import jobs, services

        register_handler(
            services.IMPORT_PARSE_JOB, jobs.parse_batch, on_final_failure=jobs.fail_parse
        )
        register_handler(
            services.IMPORT_VALIDATE_JOB, jobs.validate_batch, on_final_failure=jobs.fail_validate
        )
        register_handler(
            services.IMPORT_APPLY_JOB, jobs.run_apply, on_final_failure=jobs.fail_apply
        )
