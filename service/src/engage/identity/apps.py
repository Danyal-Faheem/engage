"""AppConfig for the engage.identity app."""

from django.apps import AppConfig


class IdentityConfig(AppConfig):
    """Configuration for the identity and authentication application."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.identity"
    label = "identity"
    verbose_name = "Identity and Authentication"
