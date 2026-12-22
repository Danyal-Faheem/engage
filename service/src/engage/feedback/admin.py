"""Django admin for event feedback: staff can read rows and delete an abusive comment."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from engage.admin_log import NamelessLogAdminMixin

from .models import EventFeedback


@admin.register(EventFeedback)
class EventFeedbackAdmin(NamelessLogAdminMixin):
    """Read-only admin view of feedback rows, with delete allowed to remove abusive comments."""

    list_display = ("event", "rating", "created_at")
    list_select_related = ("event",)
    readonly_fields = ("id", "event", "user", "rating", "comment", "created_at", "updated_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Disable creating feedback in Django admin; students send it from the event page."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Disable editing feedback in Django admin; the student owns the rating."""
        return False
