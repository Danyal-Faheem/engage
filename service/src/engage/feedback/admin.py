"""Django admin for event feedback: staff can read rows and delete an abusive answer."""

from __future__ import annotations

from typing import cast

from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest

from engage.accounts.models import User
from engage.admin_log import NamelessLogAdminMixin

from .models import EventFeedback
from .services import delete_feedback


@admin.register(EventFeedback)
class EventFeedbackAdmin(NamelessLogAdminMixin):
    """Read-only admin view of feedback rows, with delete allowed to remove abusive answers."""

    list_display = ("event", "rating", "created_at")
    list_select_related = ("event",)
    readonly_fields = ("id", "event", "user", "rating", "comment", "created_at", "updated_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Disable creating feedback in Django admin; students send it from the event page."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Disable editing feedback in Django admin; the student owns the rating."""
        return False

    def delete_model(self, request: HttpRequest, obj: EventFeedback) -> None:
        """Delete one answer through the service, which records it.

        Args:
            request: The incoming HTTP request.
            obj: The answer being deleted.
        """
        self.delete_queryset(request, EventFeedback.objects.filter(pk=obj.pk))

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[EventFeedback]) -> None:
        """Delete the selected answers through the service, which records each one.

        Args:
            request: The incoming HTTP request.
            queryset: The answers being deleted.
        """
        delete_feedback(cast(User, request.user), queryset)
