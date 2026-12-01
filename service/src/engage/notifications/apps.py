"""AppConfig for the engage.notifications app."""

from __future__ import annotations

from django.apps import AppConfig


class NotificationsConfig(AppConfig):
    """Configuration for the outbound email notifications application."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.notifications"
    label = "notifications"
    verbose_name = "Notifications"

    def ready(self) -> None:
        """Register the web push job handler that the web and worker processes both need."""
        from engage.jobs.services import register_handler

        from .push import PUSH_SEND_JOB
        from .services import deliver_push

        register_handler(PUSH_SEND_JOB, deliver_push)
