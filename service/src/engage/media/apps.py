"""AppConfig for the engage.media app."""

from django.apps import AppConfig


class MediaConfig(AppConfig):
    """Configuration for the Media application."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.media"
    label = "media"
