from django.contrib import admin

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
    list_display = ("name", "slug", "status", "visibility", "membership_policy")
    list_filter = ("status", "visibility", "membership_policy")
    search_fields = ("name", "slug")
    readonly_fields = ("created_by", "created_at", "updated_at")

    def save_model(self, request, obj, form, change):
        if change:
            current = Organization.objects.get(pk=obj.pk)
            if obj.status == Organization.Status.ARCHIVED and current.status != obj.status:
                updated = archive_organization(request.user, current)
            else:
                updated = update_organization(
                    request.user,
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
                request.user,
                slug=obj.slug,
                name=obj.name,
                description=obj.description,
                visibility=obj.visibility,
                membership_policy=obj.membership_policy,
            )
            obj.pk = created.pk
            obj.created_by_id = created.created_by_id

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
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

    def save_model(self, request, obj, form, change):
        if change:
            updated = admin_update_membership(
                request.user,
                obj,
                role=obj.role,
                state=obj.state,
                officer_title=obj.officer_title,
            )
        else:
            updated = create_membership_for_staff(
                request.user,
                obj.organization,
                obj.user,
                role=obj.role,
                state=obj.state,
                officer_title=obj.officer_title,
            )
        obj.__dict__.update(updated.__dict__)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ContextOrganization)
class ContextOrganizationAdmin(admin.ModelAdmin):
    list_display = ("context", "organization", "created_by", "created_at")
    readonly_fields = ("context", "organization", "created_by", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
