"""Django admin for badge classes and awards.

Staff create, edit and deactivate badges, and revoke awards.

Badges are never deleted here, because an award points at its badge. Awards cannot be added or
edited by hand: they come from the evaluator, and staff revoke them.
"""

from __future__ import annotations

from typing import Any, cast

from django import forms
from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import HttpRequest

from engage.accounts.models import User
from engage.admin_errors import ServiceErrorAdminMixin
from engage.media.models import MediaAsset

from .models import BadgeAward, BadgeClass
from .services import revoke_badge_award, save_badge_class


def _image_label(asset: MediaAsset) -> str:
    """Return the label that identifies a logo image in the badge picker.

    Args:
        asset: The image asset offered by the picker.

    Returns:
        The club name and the day the image was uploaded.
    """
    return f"{asset.organization.name}, uploaded {asset.created_at:%d %b %Y}"


class _ImageChoiceField(forms.ModelChoiceField):
    """Image picker that names each logo by its club and upload day, not by its id."""

    def label_from_instance(self, obj: MediaAsset) -> str:
        """Return the label for one image.

        Args:
            obj: The image asset offered by the picker.

        Returns:
            The club name and the day the image was uploaded.
        """
        return f"{obj.organization.name}, uploaded {obj.created_at:%d %b %Y}"


class BadgeClassAdminForm(forms.ModelForm):
    """Badge form that offers the readable image picker."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Swap in the image picker, keeping the model's choices and label.

        Args:
            *args: Passed to the ModelForm.
            **kwargs: Passed to the ModelForm.
        """
        super().__init__(*args, **kwargs)
        original = cast(forms.ModelChoiceField, self.fields["image"])
        self.fields["image"] = _ImageChoiceField(
            queryset=MediaAsset.objects.filter(kind=MediaAsset.Kind.ORG_LOGO).select_related(
                "organization"
            ),
            required=False,
            label=original.label,
            help_text="Choose a logo that a club has uploaded. Leave blank to show the name alone.",
        )


@admin.register(BadgeClass)
class BadgeClassAdmin(ServiceErrorAdminMixin):
    """Create, edit and deactivate badge classes. Changes are audited by the service."""

    form = BadgeClassAdminForm
    list_display = ("name", "rule_type", "rule_count", "rule_category", "issuer", "active")
    list_filter = ("active", "rule_type")
    list_select_related = ("issuer",)
    search_fields = ("name",)
    readonly_fields = ("created_by", "created_at", "updated_at")

    def has_delete_permission(self, request: HttpRequest, obj: BadgeClass | None = None) -> bool:
        """Refuse deletes. Deactivate a badge instead, so its awards keep their badge.

        Args:
            request: The admin request.
            obj: The badge, if any.

        Returns:
            Always False.
        """
        return False

    def save_model(self, request: HttpRequest, obj: BadgeClass, form: Any, change: bool) -> None:
        """Save the badge through the service, which audits it and releases a replaced image.

        Args:
            request: The incoming HTTP request.
            obj: The badge being saved.
            form: The ModelForm instance.
            change: True when editing an existing badge.
        """
        save_badge_class(cast(User, request.user), obj, created=not change)


@admin.register(BadgeAward)
class BadgeAwardAdmin(admin.ModelAdmin):
    """Read-only list of awards. Staff revoke an award with the action, which is audited."""

    list_display = ("badge", "user", "awarded_at", "revoked_at")
    list_filter = ("badge",)
    list_select_related = ("badge", "user")
    search_fields = ("badge__name", "user__email")
    actions = ("revoke_selected",)

    def get_readonly_fields(self, request: HttpRequest, obj: BadgeAward | None = None) -> Any:
        """Make every field read-only, so a change can only come through the action.

        Args:
            request: The admin request.
            obj: The award, if any.

        Returns:
            Every field name on the model.
        """
        return [field.name for field in BadgeAward._meta.concrete_fields]

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Refuse adds. Awards come only from the evaluator.

        Args:
            request: The admin request.

        Returns:
            Always False.
        """
        return False

    def has_delete_permission(self, request: HttpRequest, obj: BadgeAward | None = None) -> bool:
        """Refuse deletes. Revoke the award instead, so it cannot be given again.

        Args:
            request: The admin request.
            obj: The award, if any.

        Returns:
            Always False.
        """
        return False

    @admin.action(description="Revoke selected awards", permissions=["change"])
    def revoke_selected(self, request: HttpRequest, queryset: QuerySet[BadgeAward]) -> None:
        """Revoke each selected award that is not already revoked, and report the count.

        Args:
            request: The admin request, whose user is recorded as the actor.
            queryset: The selected awards.
        """
        actor = cast(User, request.user)
        revoked = sum(
            1
            for award in queryset.select_related("badge__issuer")
            if revoke_badge_award(actor, award)
        )
        self.message_user(request, f"Revoked {revoked} award(s).", level=messages.SUCCESS)
