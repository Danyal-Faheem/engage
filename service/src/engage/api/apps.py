"""AppConfig for the engage.api app."""

from __future__ import annotations

from django.apps import AppConfig


class ApiConfig(AppConfig):
    """Configuration for the Engage REST API application."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.api"
    verbose_name = "Engage API"
