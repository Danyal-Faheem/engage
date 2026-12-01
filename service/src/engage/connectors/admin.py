"""Django admin configuration for LMS connectors and mirror models."""

from __future__ import annotations

from typing import Any, cast

from django.contrib import admin
from django.db import transaction
from django.db.models import QuerySet
from django.http import HttpRequest

from engage.accounts.models import User
from engage.admin_errors import ServiceErrorAdminMixin
from engage.audit.services import record

from .models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
    Program,
    SiteGroup,
    SyncJob,
)
from .services import (
    delete_program,
    request_sync,
    save_connector,
    save_program,
    set_course_tracked,
    set_site_group_tracked,
)


@admin.register(Connector)
class ConnectorAdmin(ServiceErrorAdminMixin):
    """Admin configuration for LMS Connector."""

    actions = ("sync_now",)

    list_display = (
        "name",
        "kind",
        "base_url",
        "client_id",
        "enabled",
        "sync_interval",
        "updated_at",
    )
    list_filter = ("kind", "enabled")
    search_fields = ("name", "base_url", "client_id")
    readonly_fields = ("created_at", "updated_at", "secret_status", "disabled_by_platform_at")
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "name",
                    "kind",
                    "enabled",
                    "disabled_by_platform_at",
                    "login_provider",
                    "registration",
                    "base_url",
                    "internal_base_url",
                    "external_account_id",
                )
            },
        ),
        (
            "Service Credentials",
            {
                "description": (
                    "Name the environment variable holding the LMS API token or secret, or leave "
                    "it empty when a secret is stored encrypted. Secret values are never shown."
                ),
                "fields": (
                    "client_id",
                    "client_secret_env",
                    "secret_status",
                ),
            },
        ),
        (
            "Sync Policies",
            {
                "fields": (
                    "sync_interval",
                    "auto_track_launched_courses",
                    "create_course_spaces",
                    "create_group_spaces",
                    "course_staff_manage_spaces",
                )
            },
        ),
        (
            "Timestamps",
            {
                "fields": (
                    "created_at",
                    "updated_at",
                )
            },
        ),
    )

    @admin.display(description="Secret source")
    def secret_status(self, obj: Connector) -> str:
        """Say where the secret comes from without showing it.

        Args:
            obj: The connector.

        Returns:
            A short label.
        """
        return obj.secret_source

    def save_model(self, request: HttpRequest, obj: Connector, form: Any, change: bool) -> None:
        """Save the connector through the service layer and record an audit event.

        Args:
            request: The incoming HTTP request.
            obj: The Connector being saved.
            form: The ModelForm instance.
            change: True when editing an existing connector.
        """
        if "enabled" in getattr(form, "changed_data", ()):
            # A staff change replaces the platform's decision, so a later connect push must not
            # re-enable this connector.
            obj.disabled_by_platform_at = None
        save_connector(obj)
        changed_fields = [
            str(field)
            for field in getattr(form, "changed_data", ())
            if "secret" not in str(field).lower()
        ]
        record(
            "connector.changed",
            obj,
            actor=cast(User, request.user),
            changes={
                "created": not change,
                "kind": obj.kind,
                "enabled": obj.enabled,
                "changed_fields": changed_fields,
            },
        )

    def delete_model(self, request: HttpRequest, obj: Connector) -> None:
        """Record an audit event and delete the connector."""
        with transaction.atomic():
            record(
                "connector.deleted",
                obj,
                actor=cast(User, request.user),
                changes={"kind": obj.kind, "enabled": obj.enabled, "name": obj.name},
            )
            super().delete_model(request, obj)

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Connector]) -> None:
        """Record audit events for bulk-deleted connectors."""
        actor = cast(User, request.user)
        with transaction.atomic():
            for obj in queryset:
                record(
                    "connector.deleted",
                    obj,
                    actor=actor,
                    changes={"kind": obj.kind, "enabled": obj.enabled, "name": obj.name},
                )
            super().delete_queryset(request, queryset)

    @admin.action(description="Sync now: queue a manual sync for each tracked course")
    def sync_now(self, request: HttpRequest, queryset: Any) -> None:
        """Queue a manual sync job for every tracked course of the selected connectors.

        Args:
            request: The incoming HTTP request.
            queryset: Selected Connector rows.
        """
        queued = sum(request_sync(connector) for connector in queryset)
        self.message_user(request, f"Queued {queued} course sync job(s).")


@admin.register(Course)
class CourseAdmin(ServiceErrorAdminMixin):
    """Admin configuration for mirrored Course models."""

    list_display = ("title", "external_id", "connector", "tracked", "status", "synced_at")
    list_filter = ("status", "tracked", "connector")
    search_fields = ("title", "short_code", "external_id")
    readonly_fields = (
        "connector",
        "external_id",
        "title",
        "short_code",
        "starts_at",
        "ends_at",
        "status",
        "missing_since",
        "lti_context",
        "space",
        "synced_at",
        "created_at",
        "updated_at",
    )
    fields = (
        "connector",
        "external_id",
        "title",
        "short_code",
        "tracked",
        "status",
        "starts_at",
        "ends_at",
        "missing_since",
        "lti_context",
        "space",
        "synced_at",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation of mirror course records in admin."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Mirror courses are removed by retention or by connector purge, never by hand."""
        return False

    def save_model(self, request: HttpRequest, obj: Course, form: Any, change: bool) -> None:
        """Route the only editable mirror field, tracking, through the service layer.

        Args:
            request: The incoming HTTP request.
            obj: The Course being saved.
            form: The ModelForm instance.
            change: True when editing an existing course.
        """
        previous = Course.objects.get(pk=obj.pk)
        if previous.tracked == obj.tracked:
            return
        updated = set_course_tracked(previous, tracked=obj.tracked, actor=cast(User, request.user))
        obj.__dict__.update(updated.__dict__)


@admin.register(CourseGroup)
class CourseGroupAdmin(ServiceErrorAdminMixin):
    """Admin configuration for CourseGroup mirror models."""

    list_display = ("name", "kind", "course", "external_id", "synced_at")
    list_filter = ("kind", "course__connector")
    search_fields = ("name", "external_id", "course__title", "course__external_id")
    readonly_fields = ("course", "kind", "external_id", "name", "space", "synced_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation of mirror course group records in admin."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Prevent manual editing of mirror course group records in admin."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Mirror groups are removed by sync, never by hand."""
        return False


@admin.register(SiteGroup)
class SiteGroupAdmin(ServiceErrorAdminMixin):
    """Admin configuration for site groups such as Moodle cohorts.

    Staff opt a group in by ticking "tracked"; only tracked groups have members mirrored.
    """

    list_display = ("name", "connector", "external_id", "tracked", "synced_at")
    list_filter = ("tracked", "connector")
    search_fields = ("name", "external_id")
    readonly_fields = ("connector", "external_id", "name", "space", "synced_at")
    fields = ("connector", "external_id", "name", "tracked", "space", "synced_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Site groups come from the LMS, never from hand entry."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Mirror site groups are removed by sync, never by hand."""
        return False

    def save_model(self, request: HttpRequest, obj: SiteGroup, form: Any, change: bool) -> None:
        """Route the only editable field, tracking, through the service layer.

        Args:
            request: The incoming HTTP request.
            obj: The SiteGroup being saved.
            form: The ModelForm instance.
            change: True when editing an existing group.
        """
        previous = SiteGroup.objects.get(pk=obj.pk)
        if previous.tracked == obj.tracked:
            return
        updated = set_site_group_tracked(
            previous, tracked=obj.tracked, actor=cast(User, request.user)
        )
        obj.__dict__.update(updated.__dict__)


@admin.register(ExternalUser)
class ExternalUserAdmin(ServiceErrorAdminMixin):
    """Admin configuration for ExternalUser mirror models."""

    list_display = ("external_user_id", "connector", "user", "last_seen_at")
    list_filter = ("connector",)
    search_fields = ("external_user_id",)
    readonly_fields = ("connector", "external_user_id", "username", "user", "last_seen_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation of external user mirror records."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Prevent manual editing of external user mirror records."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Deleting a roster user by hand would orphan enrolments; use engage_forget_lms_user."""
        return False


@admin.register(Enrollment)
class EnrollmentAdmin(ServiceErrorAdminMixin):
    """Admin configuration for Enrollment mirror models."""

    list_display = (
        "external_user",
        "course",
        "role",
        "is_active",
        "first_seen_at",
        "last_seen_at",
        "ended_at",
    )
    list_filter = ("role", "is_active", "course__connector")
    search_fields = ("external_user__external_user_id",)
    readonly_fields = (
        "course",
        "external_user",
        "role",
        "is_active",
        "first_seen_at",
        "last_seen_at",
        "ended_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation of enrollment mirror records."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Prevent manual editing of enrollment mirror records."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Enrolments are ended by sync, never deleted by hand."""
        return False


@admin.register(CourseGroupMembership)
class CourseGroupMembershipAdmin(ServiceErrorAdminMixin):
    """Admin configuration for CourseGroupMembership mirror models."""

    list_display = ("group", "enrollment")
    readonly_fields = ("group", "enrollment")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation of group membership mirror records."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Prevent manual editing of group membership mirror records."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Group memberships follow the roster, so they are never deleted by hand."""
        return False


@admin.register(Program)
class ProgramAdmin(ServiceErrorAdminMixin):
    """Admin configuration for Program models."""

    list_display = ("name", "space", "created_by", "created_at")
    search_fields = ("name",)
    filter_horizontal = ("courses",)
    readonly_fields = ("space", "created_by", "created_at", "updated_at")
    fieldsets = (
        (
            None,
            {
                "fields": ("name", "courses"),
                "description": (
                    "Saving creates the program's space and lists the enrolled members of its "
                    "courses. Deleting a program archives its space, so members stop seeing it."
                ),
            },
        ),
        (
            "Audit",
            {"fields": ("space", "created_by", "created_at", "updated_at")},
        ),
    )

    def save_model(self, request: HttpRequest, obj: Program, form: Any, change: bool) -> None:
        """Stamp the creator on new programs.

        Args:
            request: The incoming HTTP request.
            obj: The Program being saved.
            form: The ModelForm instance.
            change: True when editing an existing program.
        """
        if not change:
            obj.created_by = cast(User, request.user)
            super().save_model(request, obj, form, change)
            return
        # The space belongs to ensure_space and the sync. A full-row save would write back the
        # space this request loaded, and clear one that a job linked after the form opened.
        obj.save(
            update_fields=[
                field.name
                for field in Program._meta.concrete_fields
                if field.name not in {"id", "space", "created_at"}
            ]
        )

    def save_related(self, request: HttpRequest, form: Any, formsets: Any, change: bool) -> None:
        """Save the course selection, then create or update the program's space and members.

        Args:
            request: The incoming HTTP request.
            form: The ModelForm instance.
            formsets: Inline formsets for the change form.
            change: True when editing an existing program.
        """
        super().save_related(request, form, formsets, change)
        save_program(form.instance)

    def delete_model(self, request: HttpRequest, obj: Program) -> None:
        """Archive the program's space, then delete the program.

        Args:
            request: The incoming HTTP request.
            obj: The Program being deleted.
        """
        delete_program(obj)

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Program]) -> None:
        """Delete programs chosen in bulk through the same path as a single delete.

        Args:
            request: The incoming HTTP request.
            queryset: The Programs selected for deletion.
        """
        for program in list(queryset):
            delete_program(program)


@admin.register(SyncJob)
class SyncJobAdmin(ServiceErrorAdminMixin):
    """Admin configuration for SyncJob queue models."""

    list_display = (
        "id",
        "connector",
        "course",
        "program",
        "reason",
        "status",
        "not_before",
        "attempts",
        "error_code",
        "error_detail",
        "finished_at",
    )
    list_filter = ("status", "reason", "connector")
    search_fields = ("error_code", "course__title", "course__external_id")
    readonly_fields = (
        "connector",
        "course",
        "program",
        "reason",
        "status",
        "not_before",
        "attempts",
        "claimed_at",
        "finished_at",
        "error_code",
        "error_detail",
        "counters",
        "created_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual addition of sync jobs via admin."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Keep sync jobs read-only in admin."""
        return False
