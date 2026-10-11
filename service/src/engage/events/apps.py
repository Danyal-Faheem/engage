"""AppConfig for the engage.events app."""

from django.apps import AppConfig


class EventsConfig(AppConfig):
    """Configuration for the Events application."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.events"
    label = "events"
