"""AppConfig for the engage.integrations app."""

from __future__ import annotations

from django.apps import AppConfig


class IntegrationsConfig(AppConfig):
    """Configuration for public API tokens and webhook endpoints."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.integrations"
    label = "integrations"
    verbose_name = "Integrations"

    def ready(self) -> None:
        """Register the webhook delivery job, with its final-failure hook, for web and worker."""
        from engage.jobs.services import register_handler

        from .services import (
            WEBHOOK_DELIVER_JOB,
            deliver_webhook,
            record_webhook_delivery_failure,
        )

        register_handler(
            WEBHOOK_DELIVER_JOB,
            deliver_webhook,
            on_final_failure=record_webhook_delivery_failure,
        )
