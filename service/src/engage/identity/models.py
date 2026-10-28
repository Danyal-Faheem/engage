"""Data models for identity, OAuth authentication, and external provider accounts."""

from __future__ import annotations

import os
import re
import uuid
from typing import ClassVar

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class LoginProvider(models.Model):
    """External authentication provider configuration."""

    PROVIDER_KINDS = [
        ("openedx", "Open edX"),
    ]

    BLOCKED_ENV_VARS: ClassVar[frozenset[str]] = frozenset(
        {
            "DJANGO_SECRET_KEY",
            "DATABASE_URL",
            "SECRET_KEY",
            "DJANGO_SETTINGS_MODULE",
        }
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=50, choices=PROVIDER_KINDS)
    name = models.CharField(max_length=120)
    base_url = models.URLField(max_length=500)
    internal_base_url = models.URLField(max_length=500, blank=True)
    client_id = models.CharField(max_length=255)
    client_secret_env = models.CharField(max_length=120)
    enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("kind", "base_url", "client_id"),
                name="identity_login_provider_unique",
            )
        ]
        ordering = ("name",)

    def __str__(self) -> str:
        """Return human-readable representation without secrets."""
        return f"{self.name} ({self.get_kind_display()})"

    def __repr__(self) -> str:
        """Return debug representation without leaking secret values or env keys."""
        return f"<LoginProvider: {self.name} [{self.kind}] ({self.id})>"

    def clean(self) -> None:
        """Validate model fields and prevent arbitrary secret exfiltration."""
        super().clean()
        if self.base_url:
            self.base_url = self.base_url.rstrip("/")
        if self.internal_base_url:
            self.internal_base_url = self.internal_base_url.rstrip("/")
        if self.client_secret_env:
            env_name = self.client_secret_env.strip()
            if not re.match(r"^[A-Z0-9_]+$", env_name):
                raise ValidationError(
                    {
                        "client_secret_env": (
                            "Must be an uppercase alphanumeric environment variable name."
                        )
                    }
                )
            upper_name = env_name.upper()
            if (
                upper_name in self.BLOCKED_ENV_VARS
                or upper_name.startswith("DJANGO_")
                or upper_name.startswith("DATABASE_")
                or upper_name.startswith("POSTGRES_")
            ):
                raise ValidationError(
                    {"client_secret_env": "Restricted environment variable name."}
                )

    @property
    def client_secret(self) -> str:
        """Read client secret from environment variable named by client_secret_env.

        Returns:
            Secret string from environment or empty string if unset.
        """
        if not self.client_secret_env:
            return ""
        return os.environ.get(self.client_secret_env, "")


class ProviderAccount(models.Model):
    """User account linked to an external login provider."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    provider = models.ForeignKey(LoginProvider, on_delete=models.PROTECT, related_name="accounts")
    external_user_id = models.CharField(max_length=255)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="provider_accounts"
    )
    username = models.CharField(max_length=255, blank=True)
    last_login_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("provider", "external_user_id"),
                name="identity_provider_account_external_id_unique",
            ),
            models.UniqueConstraint(
                fields=("provider", "user"),
                name="identity_provider_account_user_unique",
            ),
        ]
        ordering = ("-created_at",)

    def __str__(self) -> str:
        """Return human-readable string representation."""
        identifier = self.username or self.external_user_id
        return f"{self.provider.name} account for {identifier}"


class OAuthAttempt(models.Model):
    """Short-lived state tracking for in-flight OAuth2 authorization code exchanges."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    provider = models.ForeignKey(
        LoginProvider, on_delete=models.CASCADE, related_name="oauth_attempts"
    )
    state_hash = models.CharField(max_length=64, unique=True)
    code_verifier = models.CharField(max_length=128)
    session_binding = models.CharField(max_length=64)
    pending_launch = models.ForeignKey(
        "lti.PendingLaunch",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="oauth_attempts",
    )
    next_path = models.CharField(max_length=512, default="/")
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=("expires_at",), name="identity_oauth_attempt_exp_idx"),
        ]
        ordering = ("-created_at",)

    def __str__(self) -> str:
        """Return human-readable string representation."""
        return f"OAuth attempt for {self.provider.name}"

    def clean(self) -> None:
        """Ensure consistency between provider and pending launch registration."""
        super().clean()
        if self.pending_launch:
            reg_provider = self.pending_launch.registration.login_provider
            if reg_provider and self.provider_id != reg_provider.pk:
                raise ValidationError(
                    "OAuthAttempt provider must match the pending launch registration login "
                    "provider."
                )

    @property
    def is_consumed(self) -> bool:
        """Check whether this OAuth attempt has been consumed.

        Returns:
            True if consumed_at is set, False otherwise.
        """
        return self.consumed_at is not None

    @property
    def is_expired(self) -> bool:
        """Check whether this OAuth attempt has expired.

        Returns:
            True if expires_at is in the past, False otherwise.
        """
        return timezone.now() >= self.expires_at

    @property
    def is_valid(self) -> bool:
        """Check whether this OAuth attempt is active and unconsumed.

        Returns:
            True if unconsumed and unexpired, False otherwise.
        """
        return not self.is_consumed and not self.is_expired
