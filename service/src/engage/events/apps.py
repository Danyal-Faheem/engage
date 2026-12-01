"""AppConfig for the engage.events app."""

from django.apps import AppConfig


class EventsConfig(AppConfig):
    """Configuration for the Events application."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.events"
    label = "events"

    def ready(self) -> None:
        """Register the background job handlers that the web and worker processes both need."""
        from engage.jobs.services import register_handler

        from .services import NEW_EVENT_FANOUT_JOB, deliver_new_event_fanout

        register_handler(NEW_EVENT_FANOUT_JOB, deliver_new_event_fanout)
