"""Django application configuration for the audit log."""

from __future__ import annotations

from django.apps import AppConfig


class AuditConfig(AppConfig):
    """Application configuration for ``engage.audit``."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "engage.audit"
    verbose_name = "Audit Log"
