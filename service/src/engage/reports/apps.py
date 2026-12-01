"""Django application configuration for analytics and reporting."""

from __future__ import annotations

from django.apps import AppConfig


class ReportsConfig(AppConfig):
    """Application configuration for ``engage.reports``."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.reports"
    verbose_name = "Reports"
