"""AppConfig for the engage.health app."""

from __future__ import annotations

from django.apps import AppConfig


class HealthConfig(AppConfig):
    """Configuration for the checks of this install and its first-run checklist."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.health"
    label = "health"
    verbose_name = "Setup health"
