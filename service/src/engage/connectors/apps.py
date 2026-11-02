"""AppConfig for the engage.connectors app."""

from django.apps import AppConfig


class ConnectorsConfig(AppConfig):
    """Configuration for the LMS connectors application."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.connectors"
    label = "connectors"
    verbose_name = "Connectors"
