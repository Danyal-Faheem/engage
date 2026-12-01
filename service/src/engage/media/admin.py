"""Django admin configuration for uploaded media assets."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from .models import MediaAsset


@admin.register(MediaAsset)
class MediaAssetAdmin(admin.ModelAdmin):
    """Read-only admin view of uploaded images; uploads go through the API."""

    list_display = ("id", "kind", "organization", "content_type", "bytes", "created_at")
    list_filter = ("kind", "content_type")
    list_select_related = ("organization", "uploaded_by")
    search_fields = ("id", "sha256", "organization__name", "organization__slug")
    readonly_fields = (
        "id",
        "kind",
        "organization",
        "file",
        "content_type",
        "width",
        "height",
        "bytes",
        "sha256",
        "alt_text",
        "uploaded_by",
        "created_at",
        "orphaned_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Refuse adds in the admin; files must pass the upload validation.

        Args:
            request: The admin request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(self, request: HttpRequest, obj: MediaAsset | None = None) -> bool:
        """Refuse edits in the admin; assets are changed only by the upload and purge paths.

        Args:
            request: The admin request.
            obj: The asset being viewed, if any.

        Returns:
            Always False.
        """
        return False
