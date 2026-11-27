"""Django admin configuration for durable background jobs."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from .models import Job


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    """Read-only admin configuration for Job queue records."""

    list_display = (
        "id",
        "kind",
        "status",
        "attempts",
        "max_attempts",
        "not_before",
        "last_error_code",
        "claimed_by",
        "finished_at",
        "created_at",
    )
    list_filter = ("status", "kind")
    search_fields = ("id", "kind", "last_error_code", "dedupe_key", "claimed_by")
    readonly_fields = (
        "id",
        "kind",
        "payload",
        "status",
        "attempts",
        "max_attempts",
        "not_before",
        "last_error_code",
        "claimed_at",
        "claimed_by",
        "dedupe_key",
        "created_at",
        "updated_at",
        "finished_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation of background jobs via admin."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keep background jobs read-only in admin."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keep background jobs protected from manual deletion in admin."""
        return False
