"""Django admin configuration for LTI models."""

from django.contrib import admin

from .models import LaunchGrant, LTIContext, LTIDeployment, LTIIdentity, LTIRegistration


@admin.register(LTIRegistration)
class LTIRegistrationAdmin(admin.ModelAdmin):
    """Admin configuration for LTIRegistration."""

    list_display = ("issuer", "client_id", "enabled", "updated_at")
    list_filter = ("enabled",)
    search_fields = ("issuer", "client_id")


@admin.register(LTIDeployment)
class LTIDeploymentAdmin(admin.ModelAdmin):
    """Admin configuration for LTIDeployment."""

    list_display = ("deployment_id", "registration", "created_at")
    search_fields = ("deployment_id", "registration__issuer", "registration__client_id")


@admin.register(LTIIdentity)
class LTIIdentityAdmin(admin.ModelAdmin):
    """Admin configuration for LTIIdentity."""

    list_display = ("registration", "user", "created_at", "last_seen_at")
    search_fields = ("registration__issuer", "registration__client_id", "user__display_name")
    readonly_fields = ("subject",)


@admin.register(LTIContext)
class LTIContextAdmin(admin.ModelAdmin):
    """Admin configuration for LTIContext."""

    list_display = ("title", "label", "context_id", "deployment", "updated_at")
    search_fields = ("context_id", "title", "label")


@admin.register(LaunchGrant)
class LaunchGrantAdmin(admin.ModelAdmin):
    """Admin configuration for LaunchGrant."""

    list_display = (
        "user",
        "registration",
        "deployment",
        "resource_link_id",
        "expires_at",
        "revoked_at",
    )
    list_filter = ("revoked_at", "registration")
    search_fields = ("user__display_name", "resource_link_id")
    readonly_fields = ("user", "registration", "deployment", "context")
    exclude = ("session_key",)
