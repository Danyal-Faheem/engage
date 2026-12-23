"""Django admin configuration for events, registrations, and attendance."""

from __future__ import annotations

from datetime import UTC
from typing import Any, cast

from django import forms
from django.contrib import admin
from django.http import HttpRequest

from engage.accounts.models import User
from engage.admin_errors import ServiceErrorAdminMixin
from engage.admin_log import NamelessLogAdminMixin
from engage.organizations.models import Organization

from .models import (
    Attendance,
    ContextEvent,
    Event,
    EventHost,
    EventInterest,
    EventQuestion,
    EventReview,
    EventSeries,
    Registration,
    RegistrationAnswer,
)
from .services import (
    CHECKIN_NEEDS_RSVP,
    _active_registration_count,
    cancel_registration,
    create_event,
    event_needs_answers,
    register_for_event,
    revealed_checkin_pin,
    update_event,
)

_EVENT_TRANSITIONS = {
    (Event.Status.DRAFT, Event.Status.PUBLISHED),
    (Event.Status.PUBLISHED, Event.Status.CANCELLED),
}


class EventAdminForm(forms.ModelForm):
    """Event admin form that reports lifecycle and capacity rules as field errors."""

    def clean(self) -> dict[str, Any]:
        """Check the rules the event service enforces, so the admin shows them on the form.

        Returns:
            The cleaned form data.
        """
        cleaned = super().clean() or {}
        status = cleaned.get("status")
        if self.instance._state.adding:  # the UUID primary key is set before the first save
            organization = cleaned.get("organization")
            if organization is not None and organization.status != Organization.Status.ACTIVE:
                self.add_error("organization", "Archived organizations cannot create events.")
            if status is not None and status != Event.Status.DRAFT:
                self.add_error("status", "New events must start as drafts.")
            return cleaned

        current = self.instance
        if current.status == Event.Status.CANCELLED:
            self.add_error(None, "Cancelled events are immutable.")
            return cleaned
        if (
            current.organization.status != Organization.Status.ACTIVE
            and status != Event.Status.CANCELLED
        ):
            self.add_error(None, "Archived organizations cannot change events.")
        if (
            status is not None
            and status != current.status
            and (current.status, status) not in (_EVENT_TRANSITIONS)
        ):
            self.add_error("status", "Events must move draft → published → cancelled.")
        capacity = cleaned.get("capacity")
        if capacity is not None and _active_registration_count(current) > capacity:
            self.add_error("capacity", "Capacity cannot be below active registrations.")
        return cleaned


@admin.register(Event)
class EventAdmin(ServiceErrorAdminMixin):
    """Admin interface for managing Event instances."""

    form = EventAdminForm
    list_display = ("title", "organization", "starts_at", "status", "capacity")
    list_filter = ("status", "audience", "organization")
    search_fields = ("title", "organization__name")
    exclude = ("checkin_pin", "checkin_secret")
    readonly_fields = (
        "creator",
        "checkin_pin_display",
        "cancelled_by",
        "cancelled_at",
        "calendar_sequence",
        # The series link is changed only through the series service, never by hand.
        "series",
        "series_original_start",
        "series_detached",
        # Covers are attached through the API, which checks they belong to the hosting club.
        "cover",
        # Only an import sets it. Reports and badges depend on it.
        "source",
        "created_at",
        "updated_at",
    )

    @admin.display(description="Check-in PIN")
    def checkin_pin_display(self, obj: Event) -> str:
        """Show the decrypted check-in PIN to staff, or a hint when it is not available.

        Args:
            obj: The Event being viewed.

        Returns:
            The six-digit PIN, or a note when none is stored or the key cannot decrypt it.
        """
        return revealed_checkin_pin(obj) or "Not available: generate it from the event page."

    def save_model(self, request: HttpRequest, obj: Event, form: Any, change: bool) -> None:
        """Save event through service layer preserving validation and sequence logic.

        Args:
            request: The incoming HTTP request.
            obj: The Event instance being saved.
            form: The ModelForm instance.
            change: True if updating an existing event, False if creating a new one.
        """
        user = cast(User, request.user)
        # The form gives times in the campus zone. The services put them in webhooks and emails,
        # which write UTC.
        starts_at = obj.starts_at.astimezone(UTC)
        ends_at = obj.ends_at.astimezone(UTC)
        if change:
            current = Event.objects.get(pk=obj.pk)
            updated = update_event(
                user,
                current,
                title=obj.title,
                description=obj.description,
                status=obj.status,
                audience=obj.audience,
                starts_at=starts_at,
                ends_at=ends_at,
                timezone=obj.timezone,
                location=obj.location,
                capacity=obj.capacity,
                category=obj.category,
                waitlist_enabled=obj.waitlist_enabled,
                waitlist_mode=obj.waitlist_mode,
                offer_hours=obj.offer_hours,
                online_url=obj.online_url,
                accessibility_notes=obj.accessibility_notes,
                free_food=obj.free_food,
            )
        else:
            updated = create_event(
                user,
                obj.organization,
                title=obj.title,
                description=obj.description,
                status=obj.status,
                audience=obj.audience,
                starts_at=starts_at,
                ends_at=ends_at,
                event_timezone=obj.timezone,
                location=obj.location,
                capacity=obj.capacity,
                category=obj.category,
                waitlist_enabled=obj.waitlist_enabled,
                waitlist_mode=obj.waitlist_mode,
                offer_hours=obj.offer_hours,
                online_url=obj.online_url,
                accessibility_notes=obj.accessibility_notes,
                free_food=obj.free_food,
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


class RegistrationAdminForm(forms.ModelForm):
    """Registration admin form. A new registration cannot answer the event's questions here."""

    def clean(self) -> dict[str, Any]:
        """Refuse a new registration for an event with required questions, as a form error.

        Returns:
            The cleaned form data.
        """
        cleaned = super().clean() or {}
        event = cleaned.get("event")
        if self.instance._state.adding and event is not None and event_needs_answers(event):
            self.add_error("event", CHECKIN_NEEDS_RSVP)
        return cleaned


@admin.register(Registration)
class RegistrationAdmin(NamelessLogAdminMixin, ServiceErrorAdminMixin):
    """Admin interface for managing event attendee registrations."""

    form = RegistrationAdminForm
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

    def save_model(self, request: HttpRequest, obj: Registration, form: Any, change: bool) -> None:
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

    def has_delete_permission(self, request: HttpRequest, obj: Registration | None = None) -> bool:
        """Disallow direct hard deletions through admin.

        Args:
            request: The incoming HTTP request.
            obj: Optional Registration instance.

        Returns:
            Always False.
        """
        return False


@admin.register(Attendance)
class AttendanceAdmin(NamelessLogAdminMixin):
    """Admin interface for managing attendance records."""

    list_display = ("registration", "checked_in_at", "voided_at")
    readonly_fields = (
        "registration",
        "source",
        "checked_in_at",
        "checked_in_by",
        "voided_at",
        "voided_by",
        "restored_at",
        "restored_by",
        "created_at",
        "updated_at",
    )

    def has_delete_permission(self, request: HttpRequest, obj: Attendance | None = None) -> bool:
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

    def has_change_permission(self, request: HttpRequest, obj: ContextEvent | None = None) -> bool:
        """Disallow manual changes to context associations through admin.

        Args:
            request: The incoming HTTP request.
            obj: Optional ContextEvent instance.

        Returns:
            Always False.
        """
        return False

    def has_delete_permission(self, request: HttpRequest, obj: ContextEvent | None = None) -> bool:
        """Disallow manual deletions of context associations through admin.

        Args:
            request: The incoming HTTP request.
            obj: Optional ContextEvent instance.

        Returns:
            Always False.
        """
        return False


@admin.register(EventSeries)
class EventSeriesAdmin(admin.ModelAdmin):
    """Read-only admin view of repeating events. Series change through the app and the API."""

    list_display = ("title", "organization", "rrule", "status", "published_at")
    list_filter = ("status",)
    search_fields = ("title",)
    readonly_fields = (
        "id",
        "organization",
        "cover",
        "created_by",
        "rrule",
        "timezone",
        "dtstart_local",
        "duration",
        "title",
        "status",
        "published_at",
        "generated_until",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Disallow creating series through admin, so the rule is always validated.

        Args:
            request: The incoming HTTP request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(self, request: HttpRequest, obj: EventSeries | None = None) -> bool:
        """Show series read-only in admin.

        Args:
            request: The incoming HTTP request.
            obj: Optional EventSeries instance.

        Returns:
            Always False.
        """
        return False

    def has_delete_permission(self, request: HttpRequest, obj: EventSeries | None = None) -> bool:
        """Disallow deleting series through admin, since their dates are kept.

        Args:
            request: The incoming HTTP request.
            obj: Optional EventSeries instance.

        Returns:
            Always False.
        """
        return False


@admin.register(EventInterest)
class EventInterestAdmin(NamelessLogAdminMixin):
    """Read-only view of "Interested" bookmarks, for support. Students change them in the app."""

    list_display = ("event", "user", "created_at")
    list_select_related = ("event", "user")
    search_fields = ("event__title",)
    readonly_fields = ("event", "user", "created_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Refuse adding bookmarks here; the interest API is the only writer.

        Args:
            request: The admin request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(self, request: HttpRequest, obj: EventInterest | None = None) -> bool:
        """Keep bookmarks read-only in admin.

        Args:
            request: The admin request.
            obj: The bookmark, if any.

        Returns:
            Always False.
        """
        return False


@admin.register(EventQuestion)
class EventQuestionAdmin(admin.ModelAdmin):
    """Read-only view of RSVP questions, for support. Officers change them through the event API."""

    list_display = ("label", "event", "kind", "required", "sort")
    search_fields = ("label", "event__title")
    readonly_fields = ("event", "kind", "label", "help_text", "options", "required", "sort")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Refuse adding questions here; the event question API is the only writer.

        Args:
            request: The admin request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(self, request: HttpRequest, obj: EventQuestion | None = None) -> bool:
        """Keep questions read-only in admin.

        Args:
            request: The admin request.
            obj: The question, if any.

        Returns:
            Always False.
        """
        return False

    def has_delete_permission(self, request: HttpRequest, obj: EventQuestion | None = None) -> bool:
        """Refuse deleting questions here, so the append-only rule has one enforcement point.

        Args:
            request: The admin request.
            obj: The question, if any.

        Returns:
            Always False.
        """
        return False


@admin.register(RegistrationAnswer)
class RegistrationAnswerAdmin(NamelessLogAdminMixin):
    """Read-only view of attendee answers, for support. Answers are personal data."""

    list_display = ("question", "registration", "created_at")
    search_fields = ("question__label", "registration__event__title")
    readonly_fields = ("registration", "question", "value", "created_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Refuse adding answers here; RSVPs are the only writer.

        Args:
            request: The admin request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: RegistrationAnswer | None = None
    ) -> bool:
        """Keep answers read-only in admin.

        Args:
            request: The admin request.
            obj: The answer, if any.

        Returns:
            Always False.
        """
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: RegistrationAnswer | None = None
    ) -> bool:
        """Refuse deleting answers here; the purge job and erasure remove them.

        Args:
            request: The admin request.
            obj: The answer, if any.

        Returns:
            Always False.
        """
        return False


class ReadOnlyEventAdmin(admin.ModelAdmin):
    """Shared read-only settings for review and co-host rows. The services are the only writers."""

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Refuse adding rows here; the review and co-host services are the only writers.

        Args:
            request: The admin request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any | None = None) -> bool:
        """Keep rows read-only in admin.

        Args:
            request: The admin request.
            obj: The row, if any.

        Returns:
            Always False.
        """
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any | None = None) -> bool:
        """Refuse deleting rows here, since they form the review and co-host history.

        Args:
            request: The admin request.
            obj: The row, if any.

        Returns:
            Always False.
        """
        return False


@admin.register(EventReview)
class EventReviewAdmin(ReadOnlyEventAdmin):
    """Read-only record of staff decisions on events, for support."""

    list_display = ("event", "decision", "reviewer", "created_at")
    list_select_related = ("event", "reviewer")
    search_fields = ("event__title",)
    readonly_fields = ("event", "reviewer", "decision", "comment", "created_at")


@admin.register(EventHost)
class EventHostAdmin(ReadOnlyEventAdmin):
    """Read-only list of co-hosting clubs. Officers and staff change them in the app."""

    list_display = ("event", "organization", "role", "created_at")
    list_select_related = ("event", "organization")
    search_fields = ("event__title", "organization__name")
    readonly_fields = ("event", "organization", "role", "created_at")
