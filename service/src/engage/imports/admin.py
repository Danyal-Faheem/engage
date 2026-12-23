"""Read-only Django admin for import batches. The rows hold personal data and are not shown."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from .models import ImportBatch


@admin.register(ImportBatch)
class ImportBatchAdmin(admin.ModelAdmin):
    """Read-only list of who imported what, for support."""

    list_display = ("kind", "source_label", "status", "created_by", "created_at", "finished_at")
    list_filter = ("status", "kind")
    search_fields = ("id", "source_key", "source_label")
    exclude = ("headers", "mapping")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Refuse new batches here, because an import starts from a file."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keep batches read-only."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keep batches as the record of who imported what."""
        return False
