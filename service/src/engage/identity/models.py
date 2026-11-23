"""Data models for identity, OAuth authentication, and external provider accounts."""

from __future__ import annotations

import re
import uuid
from typing import ClassVar

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from engage.secret_store import describe_secret_source, resolve_client_secret

BLOCKED_SECRET_ENV_PREFIXES: frozenset[str] = frozenset(
    {
        "DJANGO_",
        "DATABASE_",
        "POSTGRES_",
        "AWS_",
        "SECRET_KEY",
    }
)

BLOCKED_SECRET_ENV_VARS: frozenset[str] = frozenset(
    {
        "DJANGO_SECRET_KEY",
        "DATABASE_URL",
        "SECRET_KEY",
        "DJANGO_SETTINGS_MODULE",
    }
)


def validate_secret_env_name(value: str) -> str:
    """Validate and normalize an environment variable name holding a secret.

    Args:
        value: Candidate environment variable name.

    Returns:
        Stripped uppercase environment variable name.

    Raises:
        ValidationError: If the value is empty, contains invalid characters,
            or uses a restricted prefix or exact name.
    """
    if not value or not value.strip():
        raise ValidationError(
            {"client_secret_env": "Must be an uppercase alphanumeric environment variable name."}
        )
    env_name = value.strip()
    if not re.match(r"^[A-Z0-9_]+$", env_name):
        raise ValidationError(
            {"client_secret_env": "Must be an uppercase alphanumeric environment variable name."}
        )
    upper_name = env_name.upper()
    if upper_name in BLOCKED_SECRET_ENV_VARS or any(
        upper_name.startswith(prefix) for prefix in BLOCKED_SECRET_ENV_PREFIXES
    ):
        raise ValidationError({"client_secret_env": "Restricted environment variable name."})
    return upper_name


class LoginProvider(models.Model):
    """External authentication provider configuration."""

    PROVIDER_KINDS = [
        ("openedx", "Open edX"),
        ("moodle", "Moodle"),
        ("canvas", "Canvas"),
    ]

    BLOCKED_ENV_VARS: ClassVar[frozenset[str]] = BLOCKED_SECRET_ENV_VARS

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=50, choices=PROVIDER_KINDS)
    name = models.CharField(max_length=120)
    base_url = models.URLField(max_length=500)
    internal_base_url = models.URLField(max_length=500, blank=True)
    client_id = models.CharField(max_length=255)
    client_secret_env = models.CharField(
        max_length=120,
        blank=True,
        help_text="Environment variable holding the client secret. Wins over a stored secret.",
    )
    client_secret_encrypted = models.TextField(
        blank=True,
        default="",
        editable=False,
        help_text="Client secret stored encrypted (set by the Moodle connect wizard).",
    )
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
            self.client_secret_env = validate_secret_env_name(self.client_secret_env)
        elif not self.client_secret_encrypted:
            raise ValidationError(
                {"client_secret_env": "Name the environment variable that holds the secret."}
            )

    @property
    def client_secret(self) -> str:
        """Resolve the client secret: the named environment variable, else the stored value.

        Returns:
            The secret, or an empty string if none is available.
        """
        return resolve_client_secret(
            self.client_secret_env, self.client_secret_encrypted, owner=f"login provider {self.pk}"
        )

    @property
    def secret_source(self) -> str:
        """Describe where the secret comes from, without revealing it.

        Returns:
            ``"environment"``, ``"database"`` or ``"none"``.
        """
        return describe_secret_source(self.client_secret_env, self.client_secret_encrypted)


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
    code_verifier = models.CharField(max_length=128, blank=True, default="")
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
