"""Application configuration for the badges app."""

from __future__ import annotations

from django.apps import AppConfig


class BadgesConfig(AppConfig):
    """Configuration for ``engage.badges``."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.badges"
    label = "badges"
    verbose_name = "Badges"
