"""Django admin configuration for outbound email queue records."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from .models import (
    Notification,
    NotificationPreference,
    OutboundEmail,
    PushSubscription,
    ReminderDispatch,
)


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
    exclude = ("to", "text", "html", "headers", "user")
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


class ReadOnlyAdminMixin(admin.ModelAdmin):
    """Keep notification records visible to staff for support but not editable."""

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation of notification records via admin."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keep notification records read-only in admin."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keep notification records protected from manual deletion in admin."""
        return False


@admin.register(Notification)
class NotificationAdmin(ReadOnlyAdminMixin):
    """Read-only admin for in-app notifications, without title or body text."""

    list_display = ("id", "kind", "organization", "event", "read_at", "created_at")
    list_filter = ("kind",)
    search_fields = ("id", "kind")
    exclude = ("user", "title", "body", "url")
    readonly_fields = ("id", "kind", "organization", "event", "read_at", "created_at")


@admin.register(PushSubscription)
class PushSubscriptionAdmin(ReadOnlyAdminMixin):
    """Read-only view of device push subscriptions. The endpoint and keys are never shown."""

    list_display = ("id", "user_id", "created_at", "last_success_at")
    exclude = ("user", "endpoint", "p256dh", "auth")
    readonly_fields = ("id", "user_agent", "created_at", "last_success_at")


@admin.register(NotificationPreference)
class NotificationPreferenceAdmin(ReadOnlyAdminMixin):
    """Read-only admin for per-kind channel preferences."""

    list_display = ("kind", "email", "in_app", "push", "updated_at")
    list_filter = ("kind", "email", "in_app", "push")
    exclude = ("user",)
    readonly_fields = ("id", "kind", "email", "in_app", "push", "updated_at")


@admin.register(ReminderDispatch)
class ReminderDispatchAdmin(ReadOnlyAdminMixin):
    """Read-only admin for sent reminders, showing no attendee details."""

    list_display = ("id", "offset", "sent_at")
    list_filter = ("offset",)
    exclude = ("registration",)
    readonly_fields = ("id", "offset", "sent_at")
