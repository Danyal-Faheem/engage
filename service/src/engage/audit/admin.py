"""Read-only Django admin configuration for append-only audit events."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from .models import AuditEvent


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    """Read-only admin interface for inspecting audit history."""

    list_display = (
        "at",
        "action",
        "actor",
        "actor_kind",
        "object_type",
        "object_id",
        "organization",
        "request_id",
    )
    list_filter = ("actor_kind", "action", "object_type")
    list_select_related = ("actor", "organization")
    search_fields = ("object_id", "request_id", "actor__email", "actor__display_name", "action")
    readonly_fields = (
        "id",
        "at",
        "actor",
        "actor_kind",
        "action",
        "object_type",
        "object_id",
        "organization",
        "changes",
        "request_id",
        "ip_hash",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Disable manual audit event creation in Django admin."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Disable editing audit events in Django admin."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Disable deleting audit events in Django admin."""
        return False
