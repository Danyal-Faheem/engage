"""Data models for identity, OAuth authentication, and external provider accounts."""

from __future__ import annotations

import ipaddress
import re
import uuid
from typing import ClassVar

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import models
from django.utils import timezone

from engage.http_guard import GuardError, parse_target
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


def is_loopback_host(host: str | None) -> bool:
    """Return whether a hostname or IP literal refers to a loopback address.

    Args:
        host: Candidate hostname or IP address without brackets.

    Returns:
        True for ``localhost`` or loopback IP addresses, False otherwise.
    """
    if not host:
        return False
    lowered = host.lower()
    if lowered == "localhost":
        return True
    try:
        return ipaddress.ip_address(lowered).is_loopback
    except ValueError:
        return False


def _require_https_if_configured(url: str, *, field_name: str) -> None:
    """Validate an HTTP(S) URL and require HTTPS outside DEBUG or loopback hosts.

    Args:
        url: Candidate URL string.
        field_name: Model field name for ValidationError reporting.

    Raises:
        ValidationError: If the URL is malformed or uses plain HTTP in non-loopback production.
    """
    try:
        target = parse_target(url, allow_http=True)
    except GuardError as exc:
        raise ValidationError({field_name: "Must be a valid http(s) URL."}) from exc
    if target.scheme == "http" and not (settings.DEBUG or is_loopback_host(target.host)):
        raise ValidationError({field_name: "Must use https:// outside local development."})


def validate_secret_env_name(value: str, field_name: str = "client_secret_env") -> str:
    """Validate and normalize an environment variable name holding a secret.

    Args:
        value: Candidate environment variable name.
        field_name: Model field name to attach to ValidationError messages.

    Returns:
        Stripped uppercase environment variable name.

    Raises:
        ValidationError: If the value is empty, contains invalid characters,
            or uses a restricted prefix or exact name.
    """
    if not value or not value.strip():
        raise ValidationError(
            {field_name: "Must be an uppercase alphanumeric environment variable name."}
        )
    env_name = value.strip()
    if not re.match(r"^[A-Z0-9_]+$", env_name):
        raise ValidationError(
            {field_name: "Must be an uppercase alphanumeric environment variable name."}
        )
    upper_name = env_name.upper()
    if upper_name in BLOCKED_SECRET_ENV_VARS or any(
        upper_name.startswith(prefix) for prefix in BLOCKED_SECRET_ENV_PREFIXES
    ):
        raise ValidationError({field_name: "Restricted environment variable name."})
    return upper_name


def validate_sp_private_key_env(value: str) -> None:
    """Validate an environment variable name holding a SAML SP signing private key.

    Args:
        value: Candidate environment variable name.

    Raises:
        ValidationError: If the name is invalid or restricted.
    """
    validate_secret_env_name(value, field_name="sp_private_key_env")


class LoginProvider(models.Model):
    """External authentication provider configuration."""

    PROVIDER_KINDS = [
        ("openedx", "Open edX"),
        ("moodle", "Moodle"),
        ("moodle_core", "Moodle 5.3+ (core OAuth 2)"),
        ("canvas", "Canvas"),
        ("oidc", "OIDC (Institutional)"),
        ("saml", "SAML 2.0 (Institutional)"),
    ]

    LMS_KINDS: ClassVar[frozenset[str]] = frozenset({"openedx", "moodle", "moodle_core", "canvas"})
    BLOCKED_ENV_VARS: ClassVar[frozenset[str]] = BLOCKED_SECRET_ENV_VARS

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=50, choices=PROVIDER_KINDS)
    name = models.CharField(max_length=120)
    base_url = models.URLField(max_length=500, blank=True, default="")
    internal_base_url = models.URLField(max_length=500, blank=True)
    issuer = models.URLField(
        max_length=500,
        blank=True,
        default="",
        help_text=("OIDC issuer identifier URL (matched verbatim, preserving any trailing slash)."),
    )
    discovery_url = models.URLField(
        max_length=500,
        blank=True,
        default="",
        help_text=(
            "Optional OIDC discovery endpoint URL; defaults to "
            "<issuer>/.well-known/openid-configuration."
        ),
    )
    scopes = models.CharField(
        max_length=500,
        blank=True,
        default="",
        help_text="Space-separated OIDC scopes; defaults to 'openid profile email' for OIDC.",
    )
    client_id = models.CharField(max_length=255, blank=True, default="")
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
    disabled_by_platform_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "Set when a platform disconnect turned this provider off. A later connect push "
            "re-enables it. Cleared by any staff change to enabled."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("kind", "base_url", "client_id"),
                condition=models.Q(kind__in=("openedx", "moodle", "moodle_core", "canvas")),
                name="identity_login_provider_lms_unique",
            ),
            models.UniqueConstraint(
                fields=("issuer", "client_id"),
                condition=models.Q(kind="oidc"),
                name="identity_login_provider_oidc_unique",
            ),
            models.CheckConstraint(
                condition=~models.Q(kind__in=("openedx", "moodle", "moodle_core", "canvas"))
                | (~models.Q(base_url="") & ~models.Q(client_id="")),
                name="identity_login_provider_lms_required_fields",
            ),
            models.CheckConstraint(
                condition=~models.Q(kind="oidc") | (~models.Q(issuer="") & ~models.Q(client_id="")),
                name="identity_login_provider_oidc_required_fields",
            ),
            models.CheckConstraint(
                condition=~models.Q(kind="saml")
                | (models.Q(client_secret_env="") & models.Q(client_secret_encrypted="")),
                name="identity_login_provider_saml_no_secret",
            ),
        ]
        ordering = ("name",)

    def __str__(self) -> str:
        """Return human-readable representation without secrets."""
        return f"{self.name} ({self.get_kind_display()})"

    def __repr__(self) -> str:
        """Return debug representation without leaking secret values or env keys."""
        return f"<LoginProvider: {self.name} [{self.kind}] ({self.id})>"

    def clean(self) -> None:
        """Validate kind-aware URLs, scopes, and secret configuration."""
        super().clean()
        if self.base_url:
            self.base_url = self.base_url.strip().rstrip("/")
        if self.internal_base_url:
            self.internal_base_url = self.internal_base_url.strip().rstrip("/")
        if self.issuer:
            # Preserve trailing slashes on OIDC issuers because iss comparison is verbatim.
            self.issuer = self.issuer.strip()
        if self.discovery_url:
            self.discovery_url = self.discovery_url.strip()
        if self.client_id:
            self.client_id = self.client_id.strip()

        if self.base_url:
            _require_https_if_configured(self.base_url, field_name="base_url")
        if self.issuer:
            _require_https_if_configured(self.issuer, field_name="issuer")
        if self.discovery_url:
            _require_https_if_configured(self.discovery_url, field_name="discovery_url")

        if self.kind in self.LMS_KINDS:
            if not self.base_url:
                raise ValidationError({"base_url": "Base URL is required for LMS login providers."})
            if not self.client_id:
                raise ValidationError(
                    {"client_id": "Client ID is required for LMS login providers."}
                )
            if self.client_secret_env:
                self.client_secret_env = validate_secret_env_name(self.client_secret_env)
            elif not self.client_secret_encrypted:
                raise ValidationError(
                    {"client_secret_env": "Name the environment variable that holds the secret."}
                )
        elif self.kind == "oidc":
            if not self.issuer:
                raise ValidationError({"issuer": "Issuer URL is required for OIDC providers."})
            if not self.client_id:
                raise ValidationError({"client_id": "Client ID is required for OIDC providers."})
            if self.client_secret_env:
                self.client_secret_env = validate_secret_env_name(self.client_secret_env)
            scope_tokens = (self.scopes.strip() or "openid profile email").split()
            if "openid" not in scope_tokens:
                raise ValidationError({"scopes": "OIDC scopes must include 'openid'."})
            self.scopes = " ".join(scope_tokens)
        elif self.kind == "saml":
            if self.client_secret_env or self.client_secret_encrypted:
                raise ValidationError(
                    {"client_secret_env": "SAML providers cannot configure an OAuth client secret."}
                )
        elif self.client_secret_env:
            self.client_secret_env = validate_secret_env_name(self.client_secret_env)

    @property
    def site_summary(self) -> str:
        """Return the configured site, issuer, or SAML IdP entity ID for admin and templates.

        Returns:
            ``issuer`` for OIDC providers, ``base_url`` for LMS-native providers,
            ``saml_config.idp_entity_id`` for SAML providers when linked, or a
            non-empty fallback if set.
        """
        if self.kind == "saml":
            try:
                return self.saml_config.idp_entity_id or ""
            except ObjectDoesNotExist:
                return ""
        if self.kind == "oidc":
            return self.issuer or self.base_url or ""
        if self.kind in self.LMS_KINDS:
            return self.base_url or self.issuer or ""
        return self.issuer or self.base_url or ""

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
    nonce = models.CharField(max_length=128, blank=True, default="")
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


TRANSIENT_NAMEID_FORMAT = "urn:oasis:names:tc:SAML:2.0:nameid-format:transient"
PERSISTENT_NAMEID_FORMAT = "urn:oasis:names:tc:SAML:2.0:nameid-format:persistent"
EMAIL_ADDRESS_NAMEID_FORMAT = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"


class SAMLProviderConfig(models.Model):
    """Institutional SAML 2.0 Service Provider and IdP trust configuration."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    provider = models.OneToOneField(
        LoginProvider, on_delete=models.CASCADE, related_name="saml_config"
    )
    idp_entity_id = models.CharField(max_length=500)
    idp_sso_url = models.URLField(max_length=500)
    idp_x509_cert_pem = models.TextField(help_text="Primary IdP signing X.509 certificate (PEM).")
    idp_x509_cert_rollover_pem = models.TextField(
        blank=True,
        default="",
        help_text="Optional secondary IdP signing X.509 certificate (PEM) for key rollover.",
    )
    sp_entity_id = models.CharField(
        max_length=500,
        blank=True,
        default="",
        help_text="Optional SP EntityID override; defaults to the SP metadata URL.",
    )
    sp_x509_cert_pem = models.TextField(
        blank=True,
        default="",
        help_text="Optional SP signing X.509 certificate (PEM) for AuthnRequest signing.",
    )
    sp_private_key_env = models.CharField(
        max_length=128,
        blank=True,
        default="",
        validators=[validate_sp_private_key_env],
        help_text="Environment variable holding the SP signing private key (PEM). Wins over DB.",
    )
    sp_private_key_encrypted = models.TextField(
        blank=True,
        default="",
        editable=False,
        help_text="SP signing private key stored encrypted.",
    )
    authn_requests_signed = models.BooleanField(default=False)
    want_assertions_signed = models.BooleanField(default=True)
    want_response_signed = models.BooleanField(default=False)
    nameid_format = models.CharField(
        max_length=255,
        blank=True,
        default=PERSISTENT_NAMEID_FORMAT,
        help_text=(
            "Expected SAML Subject NameID format URI. Using emailAddress without a stable "
            "subject_attribute relies on mutable email identifiers and can reassign accounts if "
            "an email address changes or is reused."
        ),
    )
    subject_attribute = models.CharField(max_length=255, blank=True, default="")
    username_attribute = models.CharField(max_length=255, blank=True, default="")
    email_attribute = models.CharField(max_length=255, blank=True, default="")
    display_name_attribute = models.CharField(max_length=255, blank=True, default="")
    clock_skew_seconds = models.PositiveSmallIntegerField(default=120)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(want_assertions_signed=True)
                | models.Q(want_response_signed=True),
                name="identity_saml_config_requires_signature",
            ),
            models.CheckConstraint(
                condition=models.Q(clock_skew_seconds__lte=300),
                name="identity_saml_config_clock_skew_max",
            ),
        ]

    def __str__(self) -> str:
        """Return human-readable label without secret material."""
        return f"SAML config for {self.provider.name}"

    def __repr__(self) -> str:
        """Return debug representation without exposing private keys or env var names."""
        return f"<SAMLProviderConfig: provider={self.provider_id} idp={self.idp_entity_id}>"

    def resolve_sp_private_key(self) -> str:
        """Resolve the SP signing private key: env var first, else encrypted stored value.

        Returns:
            PEM-encoded private key string, or empty string if unavailable.
        """
        return resolve_client_secret(
            self.sp_private_key_env,
            self.sp_private_key_encrypted,
            owner=f"SAML config for provider {self.provider_id}",
        )

    @property
    def sp_key_source(self) -> str:
        """Describe where the SP private key comes from without revealing it.

        Returns:
            ``"environment"``, ``"database"``, or ``"none"``.
        """
        return describe_secret_source(self.sp_private_key_env, self.sp_private_key_encrypted)

    def clean(self) -> None:
        """Validate SAML IdP trust, signature policies, NameID policy, and SP key pairing."""
        super().clean()

        self.idp_entity_id = (self.idp_entity_id or "").strip()
        self.idp_sso_url = (self.idp_sso_url or "").strip()
        self.idp_x509_cert_pem = (self.idp_x509_cert_pem or "").strip()
        self.idp_x509_cert_rollover_pem = (self.idp_x509_cert_rollover_pem or "").strip()
        self.sp_entity_id = (self.sp_entity_id or "").strip()
        self.sp_x509_cert_pem = (self.sp_x509_cert_pem or "").strip()
        self.nameid_format = (self.nameid_format or "").strip()
        self.subject_attribute = (self.subject_attribute or "").strip()
        self.username_attribute = (self.username_attribute or "").strip()
        self.email_attribute = (self.email_attribute or "").strip()
        self.display_name_attribute = (self.display_name_attribute or "").strip()

        if self.provider_id is not None and self.provider.kind != "saml":
            raise ValidationError(
                {"provider": "SAML configuration requires a LoginProvider with kind='saml'."}
            )

        if not self.idp_entity_id:
            raise ValidationError({"idp_entity_id": "IdP EntityID is required."})

        if not self.idp_sso_url:
            raise ValidationError({"idp_sso_url": "IdP SSO URL is required."})
        _require_https_if_configured(self.idp_sso_url, field_name="idp_sso_url")

        if not (self.want_assertions_signed or self.want_response_signed):
            raise ValidationError(
                {
                    "want_assertions_signed": (
                        "At least one of want_assertions_signed or want_response_signed must be "
                        "enabled."
                    )
                }
            )

        if not (0 <= self.clock_skew_seconds <= 300):
            raise ValidationError(
                {"clock_skew_seconds": "Clock skew must be between 0 and 300 seconds."}
            )

        if not self.idp_x509_cert_pem:
            raise ValidationError(
                {"idp_x509_cert_pem": "Primary IdP X.509 certificate PEM is required."}
            )
        try:
            x509.load_pem_x509_certificate(self.idp_x509_cert_pem.encode("utf-8"))
        except Exception as exc:
            raise ValidationError(
                {"idp_x509_cert_pem": "Must be a valid PEM-encoded X.509 certificate."}
            ) from exc

        if self.idp_x509_cert_rollover_pem:
            try:
                x509.load_pem_x509_certificate(self.idp_x509_cert_rollover_pem.encode("utf-8"))
            except Exception as exc:
                raise ValidationError(
                    {"idp_x509_cert_rollover_pem": "Must be a valid PEM-encoded X.509 certificate."}
                ) from exc

        if self.nameid_format == TRANSIENT_NAMEID_FORMAT and not self.subject_attribute:
            raise ValidationError(
                {
                    "nameid_format": (
                        "Transient NameID format cannot be used without a stable subject_attribute."
                    )
                }
            )

        if self.sp_private_key_env:
            self.sp_private_key_env = validate_secret_env_name(
                self.sp_private_key_env, field_name="sp_private_key_env"
            )

        sp_cert: x509.Certificate | None = None
        if self.sp_x509_cert_pem:
            try:
                sp_cert = x509.load_pem_x509_certificate(self.sp_x509_cert_pem.encode("utf-8"))
            except Exception as exc:
                raise ValidationError(
                    {"sp_x509_cert_pem": "Must be a valid PEM-encoded X.509 certificate."}
                ) from exc

        if self.authn_requests_signed:
            if not self.sp_x509_cert_pem:
                raise ValidationError(
                    {
                        "sp_x509_cert_pem": (
                            "SP X.509 certificate is required when AuthnRequest signing is enabled."
                        )
                    }
                )
            if not (self.sp_private_key_env or self.sp_private_key_encrypted):
                raise ValidationError(
                    {
                        "sp_private_key_env": (
                            "An SP private key (env var or stored) is required when AuthnRequest "
                            "signing is enabled."
                        )
                    }
                )

        key_pem = self.resolve_sp_private_key().strip()
        if key_pem:
            try:
                private_key = serialization.load_pem_private_key(
                    key_pem.encode("utf-8"), password=None
                )
            except Exception as exc:
                raise ValidationError(
                    {"sp_private_key_env": "SP private key is not a valid unencrypted PEM key."}
                ) from exc

            if not isinstance(private_key, (rsa.RSAPrivateKey, ec.EllipticCurvePrivateKey)):
                raise ValidationError(
                    {
                        "sp_private_key_env": (
                            "Unsupported SP private key algorithm; expected RSA or ECDSA."
                        )
                    }
                )

            if sp_cert is not None:
                cert_spki = sp_cert.public_key().public_bytes(
                    serialization.Encoding.DER,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
                key_spki = private_key.public_key().public_bytes(
                    serialization.Encoding.DER,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
                if cert_spki != key_spki:
                    raise ValidationError(
                        {
                            "sp_x509_cert_pem": (
                                "SP X.509 certificate public key does not match the configured SP "
                                "private key."
                            )
                        }
                    )


class SAMLAttempt(models.Model):
    """Short-lived state tracking for in-flight SAML 2.0 AuthnRequest and 2-hop ACS completion."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    provider = models.ForeignKey(
        LoginProvider, on_delete=models.CASCADE, related_name="saml_attempts"
    )
    request_id = models.CharField(max_length=128)
    relay_state_hash = models.CharField(max_length=64, unique=True)
    browser_binding_hash = models.CharField(max_length=64)
    pending_launch = models.ForeignKey(
        "lti.PendingLaunch",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="saml_attempts",
    )
    next_path = models.CharField(max_length=512, default="/")
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    completion_token_hash = models.CharField(max_length=64, blank=True, default="")
    completion_expires_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    resolved_profile_json = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("provider", "request_id"),
                name="identity_saml_attempt_provider_request_id_unique",
            ),
            models.UniqueConstraint(
                fields=("completion_token_hash",),
                condition=~models.Q(completion_token_hash=""),
                name="identity_saml_attempt_completion_token_unique",
            ),
        ]
        indexes = [
            models.Index(fields=("expires_at",), name="identity_saml_attempt_exp_idx"),
        ]
        ordering = ("-created_at",)

    def __str__(self) -> str:
        """Return human-readable string representation."""
        return f"SAML attempt for {self.provider.name}"

    def clean(self) -> None:
        """Ensure consistency between provider and pending launch registration."""
        super().clean()
        if self.pending_launch:
            reg_provider = self.pending_launch.registration.login_provider
            if reg_provider and self.provider_id != reg_provider.pk:
                raise ValidationError(
                    "SAMLAttempt provider must match the pending launch registration login "
                    "provider."
                )

    @property
    def is_consumed(self) -> bool:
        """Check whether the ACS hop has already consumed this SAML attempt.

        Returns:
            True if consumed_at is set, False otherwise.
        """
        return self.consumed_at is not None

    @property
    def is_expired(self) -> bool:
        """Check whether the initial SAML AuthnRequest window has expired.

        Returns:
            True if expires_at is in the past, False otherwise.
        """
        return timezone.now() >= self.expires_at

    @property
    def is_valid(self) -> bool:
        """Check whether this SAML attempt is ready for the ACS POST hop.

        Returns:
            True if unconsumed and unexpired, False otherwise.
        """
        return not self.is_consumed and not self.is_expired


class SAMLReplay(models.Model):
    """Assertion and Response ID replay cache scoped per SAML LoginProvider."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    provider = models.ForeignKey(
        LoginProvider, on_delete=models.CASCADE, related_name="saml_replays"
    )
    token_id_hash = models.CharField(max_length=64)
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("provider", "token_id_hash"),
                name="identity_saml_replay_provider_token_unique",
            ),
        ]
        ordering = ("-created_at",)

    def __str__(self) -> str:
        """Return human-readable string representation."""
        return f"SAML replay guard for {self.provider.name}"
