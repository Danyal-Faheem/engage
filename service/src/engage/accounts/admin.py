"""Django admin configuration for accounts app."""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.db.models import QuerySet
from django.forms import ModelForm
from django.http import HttpRequest

from engage.admin_log import NamelessLogAdminMixin

from .models import ErasureRequest, User
from .privacy import accounts_still_joined, erase_user


@admin.register(User)
class UserAdmin(NamelessLogAdminMixin, DjangoUserAdmin):
    """Admin representation for custom User model."""

    ordering = ("email",)
    list_display = (
        "email",
        "display_name",
        "is_staff",
        "is_active",
        "share_course_signals",
        "deleted_at",
    )
    list_filter = ("is_staff", "is_active", "share_course_signals")
    search_fields = ("email", "display_name")
    readonly_fields = ("date_joined", "deleted_at", "unclaimed_since", "joined_into")
    actions = ("erase_selected_users",)
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Profile", {"fields": ("display_name", "share_course_signals", "joined_into")}),
        (
            "Permissions",
            {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")},
        ),
        (
            "Important dates",
            {"fields": ("last_login", "date_joined", "unclaimed_since", "deleted_at")},
        ),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "password1", "password2", "is_staff", "is_active"),
            },
        ),
    )

    def save_model(
        self, request: HttpRequest, obj: User, form: ModelForm[User], change: bool
    ) -> None:
        """Save the account. An open one does not belong to the account it was joined to."""
        if obj.is_active:
            obj.joined_into = None
        super().save_model(request, obj, form, change)

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Disallow raw user deletion so accounts are always tombstoned safely."""
        return False

    def get_actions(self, request: HttpRequest) -> dict[Any, Any]:
        """Remove the built-in bulk delete action in favor of tombstone erasure."""
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    @admin.action(description="Erase selected users (anonymize)", permissions=["change"])
    def erase_selected_users(self, request: HttpRequest, queryset: QuerySet[User]) -> None:
        """Anonymize selected non-superuser accounts into tombstones."""
        actor = cast(User, request.user)
        erased: list[UUID] = []
        skipped_self = 0
        skipped_superuser = 0
        skipped_erased = 0

        for target in queryset.order_by("pk"):
            if target.pk == actor.pk:
                skipped_self += 1
                continue
            if target.is_superuser:
                skipped_superuser += 1
                continue
            if target.deleted_at is not None:
                skipped_erased += 1
                continue
            erase_user(target, requested_by=actor, reason="admin_action")
            erased.append(target.pk)

        if erased:
            self.message_user(
                request,
                f"Erased and anonymized {len(erased)} user account(s).",
                level=messages.SUCCESS,
            )
        for other in accounts_still_joined(erased):
            self.message_user(
                request,
                f"An erased account belonged to the same person as account {other}, which is not "
                "erased. If the person asked to be erased, erase that one too.",
                level=messages.WARNING,
            )
        if skipped_erased:
            self.message_user(
                request,
                f"Skipped {skipped_erased} already-erased user account(s).",
                level=messages.INFO,
            )
        if skipped_self:
            self.message_user(
                request,
                "Skipped your own active admin account.",
                level=messages.WARNING,
            )
        if skipped_superuser:
            self.message_user(
                request,
                f"Skipped {skipped_superuser} superuser account(s).",
                level=messages.WARNING,
            )


@admin.register(ErasureRequest)
class ErasureRequestAdmin(admin.ModelAdmin):
    """Read-only admin view for user erasure requests."""

    list_display = (
        "id",
        "user",
        "requested_by",
        "status",
        "reason",
        "requested_at",
        "completed_at",
    )
    list_filter = ("status",)
    readonly_fields = (
        "id",
        "user",
        "requested_by",
        "reason",
        "status",
        "requested_at",
        "completed_at",
    )
    ordering = ("-requested_at",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation outside erasure services."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keep erasure request records immutable in admin."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keep erasure request records immutable in admin."""
        return False
