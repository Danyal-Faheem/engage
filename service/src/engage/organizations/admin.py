"""Django admin configuration for organizations, memberships, and context links."""

from __future__ import annotations

from typing import Any, cast

from django.contrib import admin
from django.http import HttpRequest

from engage.accounts.models import User

from .models import ContextOrganization, Membership, Organization
from .services import (
    admin_update_membership,
    archive_organization,
    create_membership_for_staff,
    create_organization,
    update_organization,
)


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin):
    """Admin interface for Organization models."""

    list_display = ("name", "slug", "status", "visibility", "membership_policy")
    list_filter = ("status", "visibility", "membership_policy")
    search_fields = ("name", "slug")
    readonly_fields = ("created_by", "created_at", "updated_at")

    def save_model(
        self, request: HttpRequest, obj: Organization, form: Any, change: bool
    ) -> None:
        """Save organization through service layer maintaining invariants and audit trail.

        Args:
            request: The incoming HTTP request.
            obj: The Organization model instance being saved.
            form: The ModelForm instance.
            change: True if updating an existing record, False if adding a new one.
        """
        user = cast(User, request.user)
        if change:
            current = Organization.objects.get(pk=obj.pk)
            if obj.status == Organization.Status.ARCHIVED and current.status != obj.status:
                updated = archive_organization(user, current)
            else:
                updated = update_organization(
                    user,
                    current,
                    slug=obj.slug,
                    name=obj.name,
                    description=obj.description,
                    visibility=obj.visibility,
                    membership_policy=obj.membership_policy,
                )
            obj.__dict__.update(updated.__dict__)
        else:
            created = create_organization(
                user,
                slug=obj.slug,
                name=obj.name,
                description=obj.description,
                visibility=obj.visibility,
                membership_policy=obj.membership_policy,
            )
            obj.pk = created.pk
            obj.created_by_id = created.created_by_id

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
class MembershipAdmin(admin.ModelAdmin):
    """Admin interface for Membership models."""

    list_display = ("organization", "user", "role", "state", "officer_title")
    list_filter = ("role", "state")
    search_fields = ("organization__name", "user__email", "user__display_name")
    readonly_fields = (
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
