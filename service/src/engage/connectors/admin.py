"""Django admin configuration for LMS connectors and mirror models."""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.http import HttpRequest

from engage.admin_errors import ServiceErrorAdminMixin

from .models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
    Program,
    SyncJob,
)


@admin.register(Connector)
class ConnectorAdmin(ServiceErrorAdminMixin):
    """Admin configuration for LMS Connector."""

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
    readonly_fields = ("created_at", "updated_at")
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "name",
                    "kind",
                    "enabled",
                    "login_provider",
                    "registration",
                    "base_url",
                    "internal_base_url",
                )
            },
        ),
        (
            "OAuth Client Credentials",
            {
                "description": (
                    "Store secret in environment variable named below. "
                    "Never display or store secret values directly."
                ),
                "fields": (
                    "client_id",
                    "client_secret_env",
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


@admin.register(Program)
class ProgramAdmin(ServiceErrorAdminMixin):
    """Admin configuration for Program models."""

    list_display = ("name", "space", "created_by", "created_at")
    search_fields = ("name",)
    filter_horizontal = ("courses",)
    readonly_fields = ("created_at", "updated_at")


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
        "counters",
        "created_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual addition of sync jobs via admin."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Keep sync jobs read-only in admin."""
        return False
