"""Read-only Django admin for content reports. Staff act on reports in the queue, not here."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from .models import ContentReport


@admin.register(ContentReport)
class ContentReportAdmin(admin.ModelAdmin):
    """Read-only admin view of filed reports and how they were handled."""

    list_display = ("created_at", "target_type", "target_id", "reason", "status", "handled_at")
    list_filter = ("status", "target_type", "reason")
    list_select_related = ("reporter", "handled_by")
    search_fields = ("target_id", "reporter__email", "handled_by__email")
    readonly_fields = (
        "id",
        "reporter",
        "target_type",
        "target_id",
        "reason",
        "details",
        "status",
        "handled_by",
        "handled_at",
        "outcome_note",
        "created_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Disable creating reports in Django admin; members file them through the API."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Disable editing reports in Django admin; staff resolve them through the queue."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Disable deleting reports in Django admin, so the handling record stays."""
        return False
