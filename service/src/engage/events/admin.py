"""Django admin configuration for events, registrations, and attendance."""

from __future__ import annotations

from typing import Any, cast

from django.contrib import admin
from django.http import HttpRequest

from engage.accounts.models import User

from .models import Attendance, ContextEvent, Event, Registration
from .services import (
    cancel_registration,
    create_event,
    register_for_event,
    update_event,
)


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    """Admin interface for managing Event instances."""

    list_display = ("title", "organization", "starts_at", "status", "capacity")
    list_filter = ("status", "audience", "organization")
    search_fields = ("title", "organization__name")
    readonly_fields = (
        "creator",
        "cancelled_by",
        "cancelled_at",
        "calendar_sequence",
        "created_at",
        "updated_at",
    )

    def save_model(
        self, request: HttpRequest, obj: Event, form: Any, change: bool
    ) -> None:
        """Save event through service layer preserving validation and sequence logic.

        Args:
            request: The incoming HTTP request.
            obj: The Event instance being saved.
            form: The ModelForm instance.
            change: True if updating an existing event, False if creating a new one.
        """
        user = cast(User, request.user)
        if change:
            current = Event.objects.get(pk=obj.pk)
            updated = update_event(
                user,
                current,
                title=obj.title,
                description=obj.description,
                status=obj.status,
                audience=obj.audience,
                starts_at=obj.starts_at,
                ends_at=obj.ends_at,
                timezone=obj.timezone,
                location=obj.location,
                capacity=obj.capacity,
            )
        else:
            updated = create_event(
                user,
                obj.organization,
                title=obj.title,
                description=obj.description,
                status=obj.status,
                audience=obj.audience,
                starts_at=obj.starts_at,
                ends_at=obj.ends_at,
                event_timezone=obj.timezone,
                location=obj.location,
                capacity=obj.capacity,
            )
        obj.__dict__.update(updated.__dict__)

    def has_delete_permission(self, request: HttpRequest, obj: Event | None = None) -> bool:
        """Disallow direct hard deletions through admin.

        Args:
            request: The incoming HTTP request.
            obj: Optional Event instance.

        Returns:
            Always False.
        """
        return False


@admin.register(Registration)
class RegistrationAdmin(admin.ModelAdmin):
    """Admin interface for managing event attendee registrations."""

    list_display = ("event", "user", "status", "registered_at", "cancelled_at")
    list_filter = ("status",)
    search_fields = ("event__title", "user__email", "user__display_name")
    _readonly_fields: tuple[str, ...] = (
        "event",
        "user",
        "registered_at",
        "cancelled_by",
        "cancelled_at",
        "created_at",
        "updated_at",
    )

    def get_readonly_fields(
        self, request: HttpRequest, obj: Registration | None = None
    ) -> tuple[str, ...]:
        """Return readonly fields preventing modification of existing registrations.

        Args:
            request: The incoming HTTP request.
            obj: Optional Registration instance.

        Returns:
            Tuple of field name strings.
        """
        return self._readonly_fields if obj else ()

    def save_model(
        self, request: HttpRequest, obj: Registration, form: Any, change: bool
    ) -> None:
        """Save registration through service functions.

        Args:
            request: The incoming HTTP request.
            obj: The Registration instance being saved.
            form: The ModelForm instance.
            change: True if updating, False if creating.
        """
        user = cast(User, request.user)
        if change:
            if obj.status == Registration.Status.CANCELLED:
                updated = cancel_registration(user, obj)
            else:
                updated = register_for_event(obj.event, obj.user)
        else:
            updated = register_for_event(obj.event, obj.user)
        obj.__dict__.update(updated.__dict__)

    def has_delete_permission(
        self, request: HttpRequest, obj: Registration | None = None
    ) -> bool:
        """Disallow direct hard deletions through admin.

        Args:
            request: The incoming HTTP request.
            obj: Optional Registration instance.

        Returns:
            Always False.
        """
        return False


@admin.register(Attendance)
class AttendanceAdmin(admin.ModelAdmin):
    """Admin interface for managing attendance records."""

    list_display = ("registration", "checked_in_at", "voided_at")
    readonly_fields = (
        "registration",
        "checked_in_at",
        "checked_in_by",
        "voided_at",
        "voided_by",
        "restored_at",
        "restored_by",
        "created_at",
        "updated_at",
    )

    def has_delete_permission(
        self, request: HttpRequest, obj: Attendance | None = None
    ) -> bool:
        """Disallow direct hard deletions through admin.

        Args:
            request: The incoming HTTP request.
            obj: Optional Attendance instance.

        Returns:
            Always False.
        """
        return False


@admin.register(ContextEvent)
class ContextEventAdmin(admin.ModelAdmin):
    """Admin interface for ContextEvent associations."""

    list_display = ("context", "event", "created_by", "created_at")
    readonly_fields = ("context", "event", "created_by", "created_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Disallow manual addition of context associations through admin.

        Args:
            request: The incoming HTTP request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: ContextEvent | None = None
    ) -> bool:
        """Disallow manual changes to context associations through admin.

        Args:
            request: The incoming HTTP request.
            obj: Optional ContextEvent instance.

        Returns:
            Always False.
        """
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: ContextEvent | None = None
    ) -> bool:
        """Disallow manual deletions of context associations through admin.

        Args:
            request: The incoming HTTP request.
            obj: Optional ContextEvent instance.

        Returns:
            Always False.
        """
        return False
