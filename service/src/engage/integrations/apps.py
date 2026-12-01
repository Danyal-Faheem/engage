"""AppConfig for the engage.integrations app."""

from __future__ import annotations

from django.apps import AppConfig


class IntegrationsConfig(AppConfig):
    """Configuration for public API tokens and webhook endpoints."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.integrations"
    label = "integrations"
    verbose_name = "Integrations"
