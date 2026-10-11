"""AppConfig for the engage.lti app."""

from django.apps import AppConfig


class LTIConfig(AppConfig):
    """Configuration for the LTI integration application."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.lti"
    label = "lti"
    verbose_name = "LTI"
