"""AppConfig for the engage.moderation app."""

from __future__ import annotations

from django.apps import AppConfig


class ModerationConfig(AppConfig):
    """Configuration for content reports and their staff review."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.moderation"
    verbose_name = "Content moderation"
