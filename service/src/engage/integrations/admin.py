"""Django admin for public API tokens and webhook endpoints. Writes go through the services."""

from __future__ import annotations

from typing import Any, cast

from django import forms
from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import HttpRequest

from engage.accounts.models import User
from engage.admin_errors import ServiceErrorAdminMixin

from .models import ApiScope, ApiToken, WebhookEndpoint, WebhookEventType
from .services import (
    create_webhook_endpoint,
    issue_api_token,
    revoke_api_token,
    set_webhook_active,
    validate_webhook_url,
)


class ApiTokenForm(forms.ModelForm):
    """Form to issue an API token. The plaintext is handed to the admin once, after saving."""

    scopes = forms.MultipleChoiceField(
        choices=ApiScope.choices,
        widget=forms.CheckboxSelectMultiple,
        help_text="Read-only scopes. A token can use only the scopes it was given.",
    )

    class Meta:
        """Editable fields for issuing a token."""

        model = ApiToken
        fields = ("name", "scopes", "expires_at")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Start without an actor or a plaintext token; the admin sets the actor on save.

        Args:
            *args: Positional arguments for ModelForm.
            **kwargs: Keyword arguments for ModelForm.
        """
        super().__init__(*args, **kwargs)
        self.actor: Any = None
        self.raw_token = ""

    def save(self, commit: bool = True) -> ApiToken:  # noqa: ARG002
        """Issue the token through the service, which stores only its digest.

        Args:
            commit: Ignored. The token is always created here, so the admin can show the
                plaintext once.

        Returns:
            The stored token.
        """
        if not self.instance._state.adding:
            return cast(ApiToken, super().save(commit=False))
        token, raw = issue_api_token(
            self.actor,
            name=self.cleaned_data["name"],
            scopes=list(self.cleaned_data["scopes"]),
            expires_at=self.cleaned_data.get("expires_at"),
        )
        self.raw_token = raw
        self.instance = token
        return token

    def save_m2m(self) -> None:
        """Do nothing: a token has no many-to-many fields, and the admin calls this after save."""


@admin.register(ApiToken)
class ApiTokenAdmin(ServiceErrorAdminMixin):
    """Issue, inspect and revoke read-only public API tokens."""

    form = ApiTokenForm
    list_display = (
        "name",
        "token_prefix",
        "created_by",
        "created_at",
        "last_used_at",
        "expires_at",
        "revoked_at",
    )
    list_filter = ("revoked_at",)
    search_fields = ("name", "token_prefix")
    actions = ("revoke_tokens",)

    def get_readonly_fields(
        self, request: HttpRequest, obj: ApiToken | None = None
    ) -> tuple[str, ...]:
        """Make everything read-only once a token exists, since tokens are never edited.

        Args:
            request: The incoming HTTP request.
            obj: The token being viewed, or None when adding.

        Returns:
            The read-only field names.
        """
        if obj is None:
            return ("token_prefix", "created_by", "created_at", "last_used_at", "revoked_at")
        return (
            "name",
            "scopes",
            "expires_at",
            "token_prefix",
            "created_by",
            "created_at",
            "last_used_at",
            "revoked_at",
        )

    def save_form(self, request: HttpRequest, form: forms.ModelForm, change: bool) -> Any:  # noqa: ANN401
        """Give the form the acting staff user, so the service records who issued the token.

        Args:
            request: The incoming HTTP request.
            form: The bound form.
            change: Whether this is an edit. Tokens are never edited, so this is always False.

        Returns:
            The unsaved or saved instance, as the admin expects.
        """
        if not change and isinstance(form, ApiTokenForm):
            form.actor = request.user
        return super().save_form(request, form, change)

    def save_model(
        self, request: HttpRequest, obj: ApiToken, form: forms.ModelForm, change: bool
    ) -> None:
        """Show the plaintext of a new token once. The form has already stored it.

        Args:
            request: The incoming HTTP request.
            obj: The token instance.
            form: The saved form.
            change: Whether this is an edit.
        """
        if not change and isinstance(form, ApiTokenForm) and form.raw_token:
            self.message_user(
                request,
                f"API token created. Copy it now, it is not shown again: {form.raw_token}",
                level=messages.WARNING,
            )

    def has_delete_permission(self, request: HttpRequest, obj: ApiToken | None = None) -> bool:
        """Refuse deletion. A token is revoked, so its history stays in the audit log.

        Args:
            request: The incoming HTTP request.
            obj: The token, if any.

        Returns:
            False.
        """
        return False

    @admin.action(description="Revoke selected tokens", permissions=["change"])
    def revoke_tokens(self, request: HttpRequest, queryset: QuerySet[ApiToken]) -> None:
        """Revoke each selected token. Revoked tokens stop authenticating at once.

        Args:
            request: The incoming HTTP request.
            queryset: The selected tokens.
        """
        for token in queryset:
            revoke_api_token(cast(User, request.user), token)
        self.message_user(request, "Selected tokens are revoked.")


class WebhookEndpointForm(forms.ModelForm):
    """Form for a webhook endpoint. The URL is checked by the outbound guard on save."""

    events = forms.MultipleChoiceField(
        choices=WebhookEventType.choices,
        widget=forms.CheckboxSelectMultiple,
        help_text="Event types this endpoint receives.",
    )

    class Meta:
        """Fields an administrator can set when creating an endpoint."""

        model = WebhookEndpoint
        fields = ("name", "url", "events", "active")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Start without an actor or a secret; the admin sets the actor on save.

        Args:
            *args: Positional arguments for ModelForm.
            **kwargs: Keyword arguments for ModelForm.
        """
        super().__init__(*args, **kwargs)
        self.actor: Any = None
        self.raw_secret = ""

    def clean_url(self) -> str:
        """Vet the delivery URL with the outbound guard.

        Returns:
            The cleaned URL.
        """
        return validate_webhook_url(str(self.cleaned_data["url"]))

    def save(self, commit: bool = True) -> WebhookEndpoint:  # noqa: ARG002
        """Create the endpoint through the service, which generates and encrypts its secret.

        Args:
            commit: Ignored. The endpoint is always created here, so its secret can be shown once.

        Returns:
            The stored endpoint.
        """
        if not self.instance._state.adding:
            return cast(WebhookEndpoint, super().save(commit=False))
        endpoint, secret = create_webhook_endpoint(
            self.actor,
            name=self.cleaned_data["name"],
            url=self.cleaned_data["url"],
            events=list(self.cleaned_data["events"]),
            active=bool(self.cleaned_data.get("active", True)),
        )
        self.raw_secret = secret
        self.instance = endpoint
        return endpoint

    def save_m2m(self) -> None:
        """Do nothing: an endpoint has no many-to-many fields. The admin calls this on save."""


@admin.register(WebhookEndpoint)
class WebhookEndpointAdmin(ServiceErrorAdminMixin):
    """Create, inspect, enable and disable webhook endpoints."""

    form = WebhookEndpointForm
    list_display = ("name", "active", "failure_count", "disabled_at", "created_by", "created_at")
    list_filter = ("active",)
    search_fields = ("name",)
    actions = ("enable_endpoints", "disable_endpoints")

    def get_readonly_fields(
        self, request: HttpRequest, obj: WebhookEndpoint | None = None
    ) -> tuple[str, ...]:
        """Keep the URL and the state read-only once an endpoint exists.

        Args:
            request: The incoming HTTP request.
            obj: The endpoint being edited, or None when adding.

        Returns:
            The read-only field names.
        """
        common = ("failure_count", "disabled_at", "created_by", "created_at")
        if obj is None:
            return common
        return common + ("url", "active")

    def save_form(self, request: HttpRequest, form: forms.ModelForm, change: bool) -> Any:  # noqa: ANN401
        """Give the form the acting staff user, so the service records who created the endpoint.

        Args:
            request: The incoming HTTP request.
            form: The bound form.
            change: Whether this is an edit.

        Returns:
            The unsaved or saved instance, as the admin expects.
        """
        if not change and isinstance(form, WebhookEndpointForm):
            form.actor = request.user
        return super().save_form(request, form, change)

    def save_model(
        self, request: HttpRequest, obj: WebhookEndpoint, form: forms.ModelForm, change: bool
    ) -> None:
        """Show the signing secret once for a new endpoint, and save edits to name and events.

        Args:
            request: The incoming HTTP request.
            obj: The endpoint instance.
            form: The saved form.
            change: Whether this is an edit.
        """
        if not change and isinstance(form, WebhookEndpointForm):
            if form.raw_secret:
                self.message_user(
                    request,
                    "Webhook endpoint created. Copy its signing secret now, it is not shown "
                    f"again: {form.raw_secret}",
                    level=messages.WARNING,
                )
            return
        super().save_model(request, obj, form, change)

    @admin.action(description="Enable selected endpoints", permissions=["change"])
    def enable_endpoints(self, request: HttpRequest, queryset: QuerySet[WebhookEndpoint]) -> None:
        """Enable each selected endpoint, clearing its failure count.

        Args:
            request: The incoming HTTP request.
            queryset: The selected endpoints.
        """
        for endpoint in queryset:
            set_webhook_active(cast(User, request.user), endpoint, active=True)
        self.message_user(request, "Selected endpoints are enabled.")

    @admin.action(description="Disable selected endpoints", permissions=["change"])
    def disable_endpoints(self, request: HttpRequest, queryset: QuerySet[WebhookEndpoint]) -> None:
        """Disable each selected endpoint, so no further deliveries are sent to it.

        Args:
            request: The incoming HTTP request.
            queryset: The selected endpoints.
        """
        for endpoint in queryset:
            set_webhook_active(cast(User, request.user), endpoint, active=False)
        self.message_user(request, "Selected endpoints are disabled.")
