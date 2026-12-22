"""AppConfig for the engage.imports app."""

from __future__ import annotations

from django.apps import AppConfig


class ImportsConfig(AppConfig):
    """Configuration for file imports from another system."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.imports"
    verbose_name = "Imports"
