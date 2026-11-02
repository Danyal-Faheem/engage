"""Django admin configuration for LTI models."""

from django.contrib import admin
from django.http import HttpRequest

from .models import (
    DeepLinkSession,
    LaunchGrant,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    PendingLaunch,
    ToolKey,
)


@admin.register(LTIRegistration)
class LTIRegistrationAdmin(admin.ModelAdmin):
    """Admin configuration for LTIRegistration."""

    list_display = ("issuer", "client_id", "login_provider", "enabled", "updated_at")
    list_filter = ("enabled", "login_provider")
    list_select_related = ("login_provider",)
    search_fields = ("issuer", "client_id")


@admin.register(LTIDeployment)
class LTIDeploymentAdmin(admin.ModelAdmin):
    """Admin configuration for LTIDeployment."""

    list_display = ("deployment_id", "registration", "created_at")
    list_select_related = ("registration",)
    search_fields = ("deployment_id", "registration__issuer", "registration__client_id")


@admin.register(LTIIdentity)
class LTIIdentityAdmin(admin.ModelAdmin):
    """Admin configuration for LTIIdentity."""

    list_display = ("registration", "user", "created_at", "last_seen_at")
    list_select_related = ("registration", "user")
    search_fields = ("registration__issuer", "registration__client_id", "user__display_name")
    readonly_fields = ("registration", "user", "subject", "created_at", "last_seen_at")


@admin.register(LTIContext)
class LTIContextAdmin(admin.ModelAdmin):
    """Admin configuration for LTIContext."""

    list_display = ("title", "label", "context_id", "deployment", "updated_at")
    list_select_related = ("deployment",)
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
    list_select_related = ("user", "registration", "deployment")
    search_fields = ("user__display_name", "resource_link_id")
    readonly_fields = ("user", "registration", "deployment", "context")
    exclude = ("session_key",)


@admin.register(PendingLaunch)
class PendingLaunchAdmin(admin.ModelAdmin):
    """Admin configuration for PendingLaunch."""

    list_display = (
        "token_hash",
        "registration",
        "deployment",
        "subject",
        "expires_at",
        "consumed_at",
        "created_at",
    )
    list_filter = ("registration",)
    list_select_related = ("registration", "deployment")
    search_fields = ("token_hash", "subject", "resource_link_id", "display_name", "email")
    readonly_fields = (
        "token_hash",
        "correlation_hash",
        "registration",
        "deployment",
        "subject",
        "context",
        "resource_link_id",
        "recognized_roles",
        "display_name",
        "email",
        "document_target",
        "expires_at",
        "consumed_at",
        "created_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation of ephemeral pending launches in admin."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Prevent tampering with ephemeral pending launches in admin."""
        return False


@admin.register(ToolKey)
class ToolKeyAdmin(admin.ModelAdmin):
    """Admin configuration for ToolKey."""

    list_display = ("kid", "is_active", "created_at", "activated_at", "retired_at")
    list_filter = ("is_active",)
    readonly_fields = ("kid", "is_active", "public_jwk", "created_at", "activated_at", "retired_at")
    exclude = ("private_key_pem",)
    search_fields = ("kid",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Keys are created only by rotation (engage_rotate_tool_key), never by hand."""
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keys are view-only here, so the active key cannot be edited or deactivated."""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        """Keys are retired by rotation, never deleted, so JWKS history stays intact."""
        return False


@admin.register(DeepLinkSession)
class DeepLinkSessionAdmin(admin.ModelAdmin):
    """Admin configuration for DeepLinkSession."""

    list_display = ("id", "user", "registration", "created_at", "expires_at", "consumed_at")
    list_select_related = ("user", "registration", "deployment", "context")
    search_fields = ("id", "user__email", "user__display_name", "registration__client_id")
    readonly_fields = (
        "id",
        "user",
        "registration",
        "deployment",
        "context",
        "return_url",
        "data",
        "signed_jwt",
        "accept_multiple",
        "expires_at",
        "consumed_at",
        "created_at",
    )
