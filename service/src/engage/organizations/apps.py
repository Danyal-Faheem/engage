"""AppConfig for the engage.organizations app."""

from django.apps import AppConfig


class OrganizationsConfig(AppConfig):
    """Configuration for the Organizations application."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.organizations"
    label = "organizations"

    def ready(self) -> None:
        """Register the background job handler that delivers announcements."""
        from engage.jobs.services import register_handler

        from .services import ANNOUNCEMENT_FANOUT_JOB, deliver_announcement_fanout

        register_handler(ANNOUNCEMENT_FANOUT_JOB, deliver_announcement_fanout)
