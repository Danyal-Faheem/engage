"""Django admin configuration for outbound email queue records."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from .models import OutboundEmail


@admin.register(OutboundEmail)
class OutboundEmailAdmin(admin.ModelAdmin):
    """Read-only admin configuration for OutboundEmail without PII content."""

    list_display = (
        "id",
        "kind",
        "status",
        "attempts",
        "max_attempts",
        "not_before",
        "sent_at",
        "last_error_code",
        "created_at",
    )
    list_filter = ("status", "kind")
    search_fields = ("id", "kind", "last_error_code", "dedupe_key")
    exclude = ("to", "text", "html", "user")
    readonly_fields = (
        "id",
        "subject",
        "kind",
        "status",
        "attempts",
        "max_attempts",
        "not_before",
        "claimed_at",
        "claimed_by",
        "sent_at",
        "last_error_code",
        "dedupe_key",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation of outbound emails via admin."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keep outbound emails read-only in admin."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keep outbound emails protected from manual deletion in admin."""
        return False
