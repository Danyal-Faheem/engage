"""Django admin configuration for organizations, memberships, and context links."""

from __future__ import annotations

from typing import Any, cast

from django import forms
from django.contrib import admin
from django.http import HttpRequest

from engage.accounts.models import User
from engage.admin_errors import ServiceErrorAdminMixin

from .models import ContextOrganization, Membership, Organization
from .services import (
    admin_update_membership,
    archive_organization,
    create_membership_for_staff,
    create_organization,
    update_organization,
)


class OrganizationAdminForm(forms.ModelForm):
    """Organization admin form that reports lifecycle rules as field errors."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form, allowing kind to default to club if omitted."""
        super().__init__(*args, **kwargs)
        if "kind" in self.fields:
            self.fields["kind"].required = False
            self.fields["kind"].initial = Organization.Kind.CLUB

    def clean(self) -> dict[str, Any]:
        """Reject reactivating an archived organization, which no service supports.

        Returns:
            The cleaned form data.
        """
        cleaned = super().clean() or {}
        if not cleaned.get("kind"):
            cleaned["kind"] = Organization.Kind.CLUB
        if (
            not self.instance._state.adding
            and self.instance.status == Organization.Status.ARCHIVED
            and cleaned.get("status") == Organization.Status.ACTIVE
        ):
            self.add_error("status", "Archived organizations cannot be reactivated here.")
        return cleaned


@admin.register(Organization)
class OrganizationAdmin(ServiceErrorAdminMixin):
    """Admin interface for Organization models."""

    form = OrganizationAdminForm
    list_display = ("name", "slug", "kind", "status", "visibility", "membership_policy")
    list_filter = ("kind", "status", "visibility", "membership_policy")
    search_fields = ("name", "slug")
    readonly_fields = ("created_by", "created_at", "updated_at")

    def save_model(self, request: HttpRequest, obj: Organization, form: Any, change: bool) -> None:
        """Save every editable field through the service layer, then archive if requested.

        Args:
            request: The incoming HTTP request.
            obj: The Organization model instance being saved.
            form: The ModelForm instance.
            change: True if updating an existing record, False if adding a new one.
        """
        user = cast(User, request.user)
        fields = {
            "slug": obj.slug,
            "name": obj.name,
            "kind": obj.kind,
            "description": obj.description,
            "category": obj.category,
            "tagline": obj.tagline,
            "logo_url": obj.logo_url,
            "cover_image_url": obj.cover_image_url,
            "contact_email": obj.contact_email,
            "website_url": obj.website_url,
            "visibility": obj.visibility,
            "membership_policy": obj.membership_policy,
        }
        if change:
            current = Organization.objects.get(pk=obj.pk)
            updated = update_organization(user, current, **fields)
            if obj.status == Organization.Status.ARCHIVED and current.status != obj.status:
                updated = archive_organization(user, updated)
        else:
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
class MembershipAdmin(ServiceErrorAdminMixin):
    """Admin interface for Membership models."""

    list_display = ("organization", "user", "role", "state", "origin", "officer_title")
    list_filter = ("role", "state", "origin")
    search_fields = ("organization__name", "user__email", "user__display_name")
    readonly_fields = (
        "origin",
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
