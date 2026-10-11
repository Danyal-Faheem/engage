"""AppConfig for the engage.organizations app."""

from django.apps import AppConfig


class OrganizationsConfig(AppConfig):
    """Configuration for the Organizations application."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.organizations"
    label = "organizations"
