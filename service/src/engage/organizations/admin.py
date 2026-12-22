"""Django admin configuration for organizations, memberships, and context links."""

from __future__ import annotations

from typing import Any, cast

from django import forms
from django.contrib import admin
from django.http import HttpRequest

from engage.accounts.models import User
from engage.admin_errors import ServiceErrorAdminMixin
from engage.admin_log import NamelessLogAdminMixin

from .models import (
    Announcement,
    ContextOrganization,
    Follow,
    Membership,
    OfficerPosition,
    Organization,
    OrganizationApplication,
    OrganizationRenewal,
    Term,
)
from .services import (
    admin_update_membership,
    archive_organization,
    create_membership_for_staff,
    create_organization,
    reactivate_organization,
    update_organization,
)

# Fields the LMS sync owns on a course space. They are read-only in admin, and update_organization
# refuses them too.
COURSE_SPACE_SYNC_FIELDS: tuple[str, ...] = (
    "kind",
    "name",
    "slug",
    "visibility",
    "membership_policy",
)


class OrganizationAdminForm(forms.ModelForm):
    """Organization admin form that reports lifecycle rules as field errors."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form, allowing kind to default to club if omitted.

        Course spaces get a help note: sync owns their name and access rules.
        """
        super().__init__(*args, **kwargs)
        if "kind" in self.fields:
            self.fields["kind"].required = False
            self.fields["kind"].initial = Organization.Kind.CLUB
        if self.instance.kind == Organization.Kind.COURSE_SPACE and "description" in self.fields:
            self.fields["description"].help_text = (
                "Course spaces are managed by the LMS sync: name, access and membership come "
                "from enrolments. Officers may edit this description. A membership you change "
                "here overrides sync for that person."
            )

    def clean(self) -> dict[str, Any]:
        """Limit status edits to the ones the services apply: archive, or reactivate a club.

        Any other status change is a form error, so it is never dropped on save. Archived clubs
        cannot be reactivated here.

        Returns:
            The cleaned form data.
        """
        cleaned = super().clean() or {}
        if not cleaned.get("kind"):
            cleaned["kind"] = Organization.Kind.CLUB
        if not self.instance._state.adding:
            current = self.instance.status
            new = cleaned.get("status")
            if current == Organization.Status.ARCHIVED and new == Organization.Status.ACTIVE:
                self.add_error("status", "Archived organizations cannot be reactivated here.")
            elif new not in (None, current, Organization.Status.ARCHIVED) and not (
                current == Organization.Status.INACTIVE and new == Organization.Status.ACTIVE
            ):
                self.add_error(
                    "status",
                    "Here a club can only be archived, or an inactive club made active again.",
                )
        return cleaned


EDITABLE_ORGANIZATION_FIELDS: tuple[str, ...] = (
    "slug",
    "name",
    "kind",
    "description",
    "category",
    "tagline",
    "logo_url",
    "cover_image_url",
    "contact_email",
    "website_url",
    "visibility",
    "membership_policy",
)


@admin.register(Organization)
class OrganizationAdmin(ServiceErrorAdminMixin):
    """Admin interface for Organization models."""

    form = OrganizationAdminForm
    list_display = ("name", "slug", "kind", "status", "visibility", "membership_policy")
    list_filter = ("kind", "status", "visibility", "membership_policy")
    search_fields = ("name", "slug")
    # logo and cover are attached by officers through the upload API, not picked from a list of
    # every uploaded file here. The meeting time, links and group chat link are edited by officers
    # in the app, where they are validated; admin saves never send them to the service.
    readonly_fields = (
        "created_by",
        "created_at",
        "updated_at",
        "logo",
        "cover",
        "meeting_info",
        "links",
        "member_chat_url",
    )

    def get_readonly_fields(
        self, request: HttpRequest, obj: Organization | None = None
    ) -> tuple[str, ...]:
        """Lock the sync-owned fields of a course space in the change form.

        Args:
            request: The incoming HTTP request.
            obj: The Organization being edited, or None when adding.

        Returns:
            Read-only field names for this form.
        """
        base = tuple(super().get_readonly_fields(request, obj))
        if obj is not None and obj.kind == Organization.Kind.COURSE_SPACE:
            return base + COURSE_SPACE_SYNC_FIELDS
        return base

    def save_model(self, request: HttpRequest, obj: Organization, form: Any, change: bool) -> None:
        """Save the editable fields through the service layer, then archive if requested.

        On an edit only the fields the admin actually changed are sent, so an unchanged
        sync-owned field never trips the course-space guard.

        Args:
            request: The incoming HTTP request.
            obj: The Organization model instance being saved.
            form: The ModelForm instance.
            change: True if updating an existing record, False if adding a new one.
        """
        user = cast(User, request.user)
        if change:
            current = Organization.objects.get(pk=obj.pk)
            changed = {
                name: getattr(obj, name)
                for name in form.changed_data
                if name in EDITABLE_ORGANIZATION_FIELDS
            }
            updated = update_organization(user, current, **changed)
            if obj.status == Organization.Status.ARCHIVED and current.status != obj.status:
                updated = archive_organization(user, updated)
            elif (
                current.status == Organization.Status.INACTIVE
                and obj.status == Organization.Status.ACTIVE
            ):
                updated = reactivate_organization(user, updated)
        else:
            fields = {name: getattr(obj, name) for name in EDITABLE_ORGANIZATION_FIELDS}
            updated = create_organization(user, **fields)
        obj.__dict__.update(updated.__dict__)

    def has_delete_permission(self, request: HttpRequest, obj: Organization | None = None) -> bool:
        """Disallow direct hard deletions through admin interface.

        Args:
            request: The incoming HTTP request.
            obj: Optional Organization instance.

        Returns:
            Always False to preserve audit history.
        """
        return False


@admin.register(Membership)
class MembershipAdmin(NamelessLogAdminMixin, ServiceErrorAdminMixin):
    """Admin interface for Membership models."""

    list_display = ("organization", "user", "role", "state", "origin", "officer_title")
    list_filter = ("role", "state", "origin")
    search_fields = ("organization__name", "user__email", "user__display_name")
    # The seat fields are set through the appointment API. save_model passes only the title on, so
    # they are read-only here rather than silently dropped on save.
    readonly_fields = (
        "origin",
        "position",
        "term",
        "starts_on",
        "ends_on",
        "decision_by",
        "decision_at",
        "removed_by",
        "removed_at",
        "role_changed_by",
        "role_changed_at",
        "restored_by",
        "restored_at",
        "created_at",
        "updated_at",
    )

    def save_model(self, request: HttpRequest, obj: Membership, form: Any, change: bool) -> None:
        """Save membership through audited service functions.

        Args:
            request: The incoming HTTP request.
            obj: The Membership model instance being saved.
            form: The ModelForm instance.
            change: True if updating an existing record, False if adding a new one.
        """
        user = cast(User, request.user)
        if change:
            updated = admin_update_membership(
                user,
                obj,
                role=obj.role,
                state=obj.state,
                officer_title=obj.officer_title,
            )
        else:
            updated = create_membership_for_staff(
                user,
                obj.organization,
                obj.user,
                role=obj.role,
                state=obj.state,
                officer_title=obj.officer_title,
            )
        obj.__dict__.update(updated.__dict__)

    def has_delete_permission(self, request: HttpRequest, obj: Membership | None = None) -> bool:
        """Disallow direct hard deletions through admin interface.

        Args:
            request: The incoming HTTP request.
            obj: Optional Membership instance.

        Returns:
            Always False to enforce state transitions.
        """
        return False


@admin.register(ContextOrganization)
class ContextOrganizationAdmin(admin.ModelAdmin):
    """Admin interface for ContextOrganization associations."""

    list_display = ("context", "organization", "created_by", "created_at")
    readonly_fields = ("context", "organization", "created_by", "created_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Disallow manual addition of context associations through admin.

        Args:
            request: The incoming HTTP request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: ContextOrganization | None = None
    ) -> bool:
        """Disallow manual edits to context associations through admin.

        Args:
            request: The incoming HTTP request.
            obj: Optional ContextOrganization instance.

        Returns:
            Always False.
        """
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: ContextOrganization | None = None
    ) -> bool:
        """Disallow manual deletions of context associations through admin.

        Args:
            request: The incoming HTTP request.
            obj: Optional ContextOrganization instance.

        Returns:
            Always False.
        """
        return False


@admin.register(Announcement)
class AnnouncementAdmin(admin.ModelAdmin):
    """Read-only view of announcements. Posting, editing and removal go through the services."""

    list_display = ("title", "organization", "audience", "published_at", "removed_at")
    list_filter = ("audience",)
    search_fields = ("title",)
    readonly_fields = (
        "organization",
        "author",
        "title",
        "body",
        "audience",
        "published_at",
        "edited_at",
        "removed_at",
        "removed_by",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Refuse adding announcements here, because posting must go through the service.

        Args:
            request: The admin request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Refuse changes here, because edits and removals must go through the services.

        Args:
            request: The admin request.
            obj: The announcement, if any.

        Returns:
            Always False. The detail page still shows the fields read-only.
        """
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Refuse deletion. Announcements are removed, not deleted, so the audit trail stays.

        Args:
            request: The admin request.
            obj: The announcement, if any.

        Returns:
            Always False.
        """
        return False


@admin.register(OfficerPosition)
class OfficerPositionAdmin(admin.ModelAdmin):
    """Read-only view of officer positions. Staff change them in the club's Members tab."""

    list_display = ("title", "organization", "sort", "is_primary_contact")
    search_fields = ("title", "organization__name")
    readonly_fields = ("organization", "title", "sort", "is_primary_contact", "handover_notes")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Refuse adding positions here; the positions API and service are the writers.

        Args:
            request: The admin request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: OfficerPosition | None = None
    ) -> bool:
        """Keep positions read-only in admin.

        Args:
            request: The admin request.
            obj: The position, if any.

        Returns:
            Always False.
        """
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: OfficerPosition | None = None
    ) -> bool:
        """Refuse deleting positions here; the service checks that no officer holds one.

        Args:
            request: The admin request.
            obj: The position, if any.

        Returns:
            Always False.
        """
        return False


@admin.register(Term)
class TermAdmin(admin.ModelAdmin):
    """Staff maintain academic terms here. The model's clean refuses overlaps and bad dates."""

    list_display = ("name", "starts_on", "ends_on")
    search_fields = ("name",)


@admin.register(Follow)
class FollowAdmin(NamelessLogAdminMixin):
    """Read-only view of club follows, for support. Students follow and unfollow in the app."""

    list_display = ("organization", "user", "created_at")
    list_select_related = ("organization", "user")
    search_fields = ("organization__name",)
    readonly_fields = ("organization", "user", "created_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Refuse adding follows here; the follow API is the only writer.

        Args:
            request: The admin request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(self, request: HttpRequest, obj: Follow | None = None) -> bool:
        """Keep follow rows read-only in admin.

        Args:
            request: The admin request.
            obj: The follow row, if any.

        Returns:
            Always False.
        """
        return False


class _ReadOnlyClubRegistrationAdmin(admin.ModelAdmin):
    """Read-only base for club registration rows. Staff decide them in the review queue."""

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Refuse adding rows here; the club registration API is the only writer.

        Args:
            request: The admin request.

        Returns:
            Always False.
        """
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any | None = None) -> bool:
        """Refuse changing rows here, so decisions and their audit trail stay in the services.

        Args:
            request: The admin request.
            obj: The row, or None for the list.

        Returns:
            Always False. The rows stay viewable.
        """
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any | None = None) -> bool:
        """Refuse deleting rows here.

        Args:
            request: The admin request.
            obj: The row, or None for the list.

        Returns:
            Always False.
        """
        return False


@admin.register(OrganizationApplication)
class OrganizationApplicationAdmin(_ReadOnlyClubRegistrationAdmin):
    """Read-only view of club applications, for support."""

    list_display = ("proposed_name", "status", "submitted_at", "reviewed_at")
    list_filter = ("status",)
    search_fields = ("proposed_name", "proposed_slug")
    readonly_fields = (
        "proposed_name",
        "proposed_slug",
        "purpose",
        "category",
        "advisor_name",
        "advisor_email",
        "status",
        "submitted_by",
        "reviewer",
        "review_comment",
        "created_organization",
        "submitted_at",
        "reviewed_at",
        "created_at",
    )


@admin.register(OrganizationRenewal)
class OrganizationRenewalAdmin(_ReadOnlyClubRegistrationAdmin):
    """Read-only view of club renewals, for support."""

    list_display = ("organization", "term", "status", "submitted_at", "reviewed_at")
    list_filter = ("status", "term")
    list_select_related = ("organization", "term")
    search_fields = ("organization__name",)
    readonly_fields = (
        "organization",
        "term",
        "status",
        "submitted_by",
        "reviewer",
        "comment",
        "submitted_at",
        "reviewed_at",
        "created_at",
    )
