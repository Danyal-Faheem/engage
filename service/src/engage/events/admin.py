from django.contrib import admin

from .models import Attendance, ContextEvent, Event, Registration
from .services import (
    cancel_registration,
    create_event,
    register_for_event,
    update_event,
)


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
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

    def save_model(self, request, obj, form, change):
        if change:
            current = Event.objects.get(pk=obj.pk)
            updated = update_event(
                request.user,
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
                request.user,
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

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Registration)
class RegistrationAdmin(admin.ModelAdmin):
    list_display = ("event", "user", "status", "registered_at", "cancelled_at")
    list_filter = ("status",)
    search_fields = ("event__title", "user__email", "user__display_name")
    _readonly_fields = (
        "event",
        "user",
        "registered_at",
        "cancelled_by",
        "cancelled_at",
        "created_at",
        "updated_at",
    )

    def get_readonly_fields(self, request, obj=None):
        return self._readonly_fields if obj else ()

    def save_model(self, request, obj, form, change):
        if change:
            if obj.status == Registration.Status.CANCELLED:
                updated = cancel_registration(request.user, obj)
            else:
                updated = register_for_event(obj.event, obj.user)
        else:
            updated = register_for_event(obj.event, obj.user)
        obj.__dict__.update(updated.__dict__)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Attendance)
class AttendanceAdmin(admin.ModelAdmin):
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

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ContextEvent)
class ContextEventAdmin(admin.ModelAdmin):
    list_display = ("context", "event", "created_by", "created_at")
    readonly_fields = ("context", "event", "created_by", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
