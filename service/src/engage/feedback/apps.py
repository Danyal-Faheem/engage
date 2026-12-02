"""AppConfig for the engage.feedback app."""

from __future__ import annotations

from django.apps import AppConfig


class FeedbackConfig(AppConfig):
    """Configuration for post-event ratings and comments."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.feedback"
    verbose_name = "Event feedback"
