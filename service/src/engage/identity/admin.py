"""Django admin configuration for identity and external provider models."""

from __future__ import annotations

from typing import Any, cast

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import QuerySet
from django.http import HttpRequest

from engage.accounts.models import User
from engage.admin_log import NamelessLogAdminMixin
from engage.audit.services import record
from engage.identity.saml import build_sp_urls
from engage.lti.services import PublicUrlNotConfiguredError
from engage.secret_store import SecretStoreError, encrypt, key_problem

from .models import (
    EMAIL_ADDRESS_NAMEID_FORMAT,
    LoginProvider,
    ProviderAccount,
    SAMLProviderConfig,
)


class SAMLProviderConfigForm(forms.ModelForm):
    """Admin form for SAMLProviderConfig supporting write-only encrypted SP private key input."""

    idp_sso_url = forms.URLField(
        label="IdP SSO URL",
        max_length=500,
        assume_scheme="https",
    )
    sp_private_key = forms.CharField(
        required=False,
        label="SP signing private key (PEM, stored encrypted)",
        widget=forms.Textarea(attrs={"rows": 5, "autocomplete": "off"}),
        help_text=(
            "Paste an unencrypted PEM private key to encrypt and store in the database. "
            "Leave blank to keep the existing stored key. An environment variable set in "
            "'sp_private_key_env' always wins."
        ),
    )
    clear_sp_private_key = forms.BooleanField(
        required=False,
        label="Clear stored SP private key",
        help_text="Remove any encrypted SP private key stored in the database.",
    )

    class Meta:
        model = SAMLProviderConfig
        fields = (
            "idp_entity_id",
            "idp_sso_url",
            "idp_x509_cert_pem",
            "idp_x509_cert_rollover_pem",
            "sp_entity_id",
            "sp_x509_cert_pem",
            "sp_private_key_env",
            "authn_requests_signed",
            "want_assertions_signed",
            "want_response_signed",
            "nameid_format",
            "subject_attribute",
            "username_attribute",
            "email_attribute",
            "display_name_attribute",
            "clock_skew_seconds",
        )

    def clean(self) -> dict[str, Any]:
        """Validate secret store availability and stage encrypted SP key before model clean."""
        cleaned = super().clean() or {}
        raw_key = (cleaned.get("sp_private_key") or "").strip()
        clear_key = bool(cleaned.get("clear_sp_private_key"))
        if raw_key and clear_key:
            raise forms.ValidationError(
                "Cannot both set a new SP private key and clear the stored SP private key."
            )
        if clear_key:
            self.instance.sp_private_key_encrypted = ""
        elif raw_key:
            problem = key_problem()
            if problem is not None:
                raise forms.ValidationError(problem.detail)
            try:
                self.instance.sp_private_key_encrypted = encrypt(raw_key)
            except SecretStoreError as exc:
                raise forms.ValidationError(exc.detail) from exc
        return cleaned

    def save(self, commit: bool = True) -> SAMLProviderConfig:
        """Persist the staged encrypted SP private key on the SAMLProviderConfig."""
        instance: SAMLProviderConfig = super().save(commit=False)
        if commit:
            instance.save()
        return instance


class SAMLProviderConfigInline(admin.StackedInline):
    """Inline SAML 2.0 configuration attached to LoginProviderAdmin."""

    model = SAMLProviderConfig
    form = SAMLProviderConfigForm
    extra = 0
    max_num = 1
    can_delete = True
    readonly_fields = (
        "sp_key_status",
        "sp_metadata_url_display",
        "sp_acs_url_display",
        "created_at",
        "updated_at",
    )
    fieldsets = (
        (
            "IdP Trust & Endpoints",
            {
                "fields": (
                    "idp_entity_id",
                    "idp_sso_url",
                    "idp_x509_cert_pem",
                    "idp_x509_cert_rollover_pem",
                )
            },
        ),
        (
            "Service Provider Identity & Signing",
            {
                "fields": (
                    "sp_metadata_url_display",
                    "sp_acs_url_display",
                    "sp_entity_id",
                    "sp_x509_cert_pem",
                    "sp_private_key_env",
                    "sp_private_key",
                    "clear_sp_private_key",
                    "sp_key_status",
                )
            },
        ),
        (
            "Security Policy & Attribute Mapping",
            {
                "fields": (
                    "authn_requests_signed",
                    "want_assertions_signed",
                    "want_response_signed",
                    "nameid_format",
                    "subject_attribute",
                    "username_attribute",
                    "email_attribute",
                    "display_name_attribute",
                    "clock_skew_seconds",
                )
            },
        ),
        (
            "Timestamps",
            {
                "fields": ("created_at", "updated_at"),
            },
        ),
    )

    @admin.display(description="SP private key source")
    def sp_key_status(self, obj: SAMLProviderConfig) -> str:
        """Report where the SP private key comes from without exposing it."""
        return obj.sp_key_source

    @admin.display(description="SP Metadata URL")
    def sp_metadata_url_display(self, obj: SAMLProviderConfig) -> str:
        """Return the canonical SP metadata URL for existing SAML providers."""
        if not obj.provider_id:
            return "(Available after saving provider)"
        try:
            sp_entity_id, _ = build_sp_urls(obj)
            if obj.sp_entity_id.strip():
                from django.urls import reverse

                from engage.lti.services import public_base_url

                metadata_path = reverse(
                    "identity:saml_metadata", kwargs={"provider_id": obj.provider_id}
                )
                return f"{public_base_url()}{metadata_path}"
            return sp_entity_id
        except PublicUrlNotConfiguredError as exc:
            return f"(Unavailable: {exc})"

    @admin.display(description="SP ACS URL (HTTP-POST)")
    def sp_acs_url_display(self, obj: SAMLProviderConfig) -> str:
        """Return the canonical SP ACS URL for existing SAML providers."""
        if not obj.provider_id:
            return "(Available after saving provider)"
        try:
            _, acs_url = build_sp_urls(obj)
            return acs_url
        except PublicUrlNotConfiguredError as exc:
            return f"(Unavailable: {exc})"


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
    readonly_fields = ("created_at", "updated_at", "secret_status", "disabled_by_platform_at")
    fieldsets = (
        (
            None,
            {
                "fields": ("name", "kind", "enabled", "disabled_by_platform_at"),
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

    def get_inlines(self, request: HttpRequest, obj: LoginProvider | None) -> tuple[type[Any], ...]:
        """Show SAMLProviderConfigInline only for new or SAML providers."""
        if obj is None or obj.kind == "saml":
            return (SAMLProviderConfigInline,)
        try:
            _ = obj.saml_config
        except ObjectDoesNotExist:
            return ()
        return (SAMLProviderConfigInline,)

    def save_model(self, request: HttpRequest, obj: LoginProvider, form: Any, change: bool) -> None:
        """Save the login provider and record an audit event.

        Args:
            request: The current admin request.
            obj: The LoginProvider being saved.
            form: The admin model form.
            change: True when editing an existing login provider.
        """
        if "enabled" in getattr(form, "changed_data", ()):
            # A staff change replaces the platform's decision, so a later connect push must not
            # re-enable this provider.
            obj.disabled_by_platform_at = None
        super().save_model(request, obj, form, change)
        changed_fields = [
            str(field)
            for field in getattr(form, "changed_data", ())
            if "secret" not in str(field).lower()
        ]
        record(
            "provider.changed",
            obj,
            actor=cast(User, request.user),
            changes={
                "created": not change,
                "kind": obj.kind,
                "enabled": obj.enabled,
                "changed_fields": changed_fields,
            },
        )

    def delete_model(self, request: HttpRequest, obj: LoginProvider) -> None:
        """Record an audit event and delete the login provider."""
        with transaction.atomic():
            record(
                "provider.deleted",
                obj,
                actor=cast(User, request.user),
                changes={"kind": obj.kind, "enabled": obj.enabled, "name": obj.name},
            )
            super().delete_model(request, obj)

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[LoginProvider]) -> None:
        """Record audit events for bulk-deleted login providers."""
        actor = cast(User, request.user)
        with transaction.atomic():
            for obj in queryset:
                record(
                    "provider.deleted",
                    obj,
                    actor=actor,
                    changes={"kind": obj.kind, "enabled": obj.enabled, "name": obj.name},
                )
            super().delete_queryset(request, queryset)

    def save_formset(self, request: HttpRequest, form: Any, formset: Any, change: bool) -> None:
        """Warn staff on emailAddress NameID and audit inline SAML configuration changes.

        Args:
            request: The current admin request.
            form: The parent LoginProvider form.
            formset: The inline formset being saved.
            change: Whether the parent LoginProvider is being updated.
        """
        super().save_formset(request, form, formset, change)
        new_objects = list(getattr(formset, "new_objects", ()))
        changed_objects = list(getattr(formset, "changed_objects", ()))
        deleted_objects = list(getattr(formset, "deleted_objects", ()))
        saved_instances = [*new_objects, *(obj for obj, _ in changed_objects)]
        saml_touched = any(
            isinstance(obj, SAMLProviderConfig) for obj in [*saved_instances, *deleted_objects]
        )
        if saml_touched and isinstance(form.instance, LoginProvider):
            changed_saml_fields = sorted(
                {
                    str(field)
                    for _obj, fields in changed_objects
                    for field in fields
                    if "secret" not in str(field).lower() and "key" not in str(field).lower()
                }
            )
            record(
                "provider.changed",
                form.instance,
                actor=cast(User, request.user),
                changes={
                    "kind": form.instance.kind,
                    "enabled": form.instance.enabled,
                    "saml_config_changed": True,
                    "saml_created": len(new_objects),
                    "saml_deleted": len(deleted_objects),
                    "changed_fields": changed_saml_fields,
                },
            )
        for instance in saved_instances:
            if (
                isinstance(instance, SAMLProviderConfig)
                and instance.nameid_format == EMAIL_ADDRESS_NAMEID_FORMAT
                and not instance.subject_attribute.strip()
            ):
                self.message_user(
                    request,
                    "Warning: using the emailAddress NameID format without a stable "
                    "subject_attribute can reassign an account if the IdP reuses or changes an "
                    "email address.",
                    messages.WARNING,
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
class ProviderAccountAdmin(NamelessLogAdminMixin):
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
