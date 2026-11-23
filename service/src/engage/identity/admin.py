"""Django admin configuration for identity and external provider models."""

from django.contrib import admin
from django.http import HttpRequest

from .models import LoginProvider, ProviderAccount


@admin.register(LoginProvider)
class LoginProviderAdmin(admin.ModelAdmin):
    """Admin configuration for LoginProvider."""

    list_display = (
        "name",
        "kind",
        "site_summary_display",
        "client_id",
        "enabled",
        "updated_at",
    )
    list_filter = ("kind", "enabled")
    search_fields = ("name", "base_url", "issuer", "client_id")
    readonly_fields = ("created_at", "updated_at", "secret_status")
    fieldsets = (
        (
            None,
            {
                "fields": ("name", "kind", "enabled"),
            },
        ),
        (
            "LMS OAuth Settings",
            {
                "fields": ("base_url", "internal_base_url"),
            },
        ),
        (
            "OIDC Settings",
            {
                "fields": ("issuer", "discovery_url", "scopes"),
            },
        ),
        (
            "Client Credentials",
            {
                "fields": ("client_id", "client_secret_env", "secret_status"),
            },
        ),
        (
            "Timestamps",
            {
                "fields": ("created_at", "updated_at"),
            },
        ),
    )

    @admin.display(description="Site / Issuer")
    def site_summary_display(self, obj: LoginProvider) -> str:
        """Return the provider's base URL or OIDC issuer for list display.

        Args:
            obj: The login provider.

        Returns:
            Primary site or issuer URL string.
        """
        return obj.site_summary

    @admin.display(description="Secret source")
    def secret_status(self, obj: LoginProvider) -> str:
        """Say where the secret comes from without showing it.

        Args:
            obj: The login provider.

        Returns:
            A short label.
        """
        return obj.secret_source


@admin.register(ProviderAccount)
class ProviderAccountAdmin(admin.ModelAdmin):
    """Admin configuration for ProviderAccount."""

    list_display = (
        "provider",
        "user",
        "external_user_id",
        "username",
        "last_login_at",
        "created_at",
    )
    list_filter = ("provider",)
    list_select_related = ("provider", "user")
    search_fields = ("external_user_id", "username", "user__display_name", "user__email")
    readonly_fields = (
        "provider",
        "user",
        "external_user_id",
        "last_login_at",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Prevent manual creation of provider accounts in admin."""
        return False
