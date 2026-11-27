"""AppConfig for the engage.notifications app."""

from __future__ import annotations

from django.apps import AppConfig


class NotificationsConfig(AppConfig):
    """Configuration for the outbound email notifications application."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.notifications"
    label = "notifications"
    verbose_name = "Notifications"
