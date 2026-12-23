"""LTI 1.3 models for registrations, deployments, identities, contexts, and grants."""

from __future__ import annotations

import uuid
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from engage.http_guard import normalize_site_url


class LTIRegistration(models.Model):
    """One exact platform registration identified by issuer and client ID."""

    class Source(models.TextChoices):
        """How a registration came to exist."""

        MANUAL = "manual", "Manual"
        DYNAMIC = "dynamic", "Dynamic registration"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    issuer = models.URLField(max_length=500)
    client_id = models.CharField(max_length=255)
    auth_login_url = models.URLField(max_length=1000)
    auth_token_url = models.URLField(max_length=1000)
    platform_jwks_url = models.URLField(max_length=1000)
    trusted_internal_jwks_url = models.URLField(max_length=1000, blank=True)
    login_provider = models.ForeignKey(
        "identity.LoginProvider",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="lti_registrations",
    )
    enabled = models.BooleanField(default=True)
    nrps_auto_mirror = models.BooleanField(
        default=True,
        help_text=(
            "Automatically create and sync course spaces via LTI NRPS 2.0 on first launch "
            "when no native connector applies."
        ),
    )
    # Dynamic Registration creates the row with enabled=False; staff approve it in admin.
    source = models.CharField(max_length=16, choices=Source.choices, default=Source.MANUAL)
    platform_family = models.CharField(max_length=64, blank=True, default="")
    platform_version = models.CharField(max_length=64, blank=True, default="")
    # Only the URI the platform returned. The registration_access_token is never stored.
    registration_client_uri = models.URLField(max_length=1000, blank=True, default="")
    allowed_service_origins = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Optional JSON list of extra allowed LTI service origins "
            '(e.g. ["https://tenant.instructure.com"]).'
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("issuer", "client_id"),
                name="lti_registration_issuer_client_unique",
            )
        ]
        ordering = ("issuer", "client_id")

    def __str__(self) -> str:
        """Return string representation of the LTI registration."""
        return f"{self.issuer} ({self.client_id})"

    def clean(self) -> None:
        """Validate and normalize ``allowed_service_origins``."""
        super().clean()
        if not isinstance(self.allowed_service_origins, list):
            raise ValidationError(
                {"allowed_service_origins": "Allowed service origins must be a JSON list."}
            )
        normalized_origins: list[str] = []
        seen: set[str] = set()
        for entry in self.allowed_service_origins:
            if not isinstance(entry, str) or not entry:
                raise ValidationError(
                    {
                        "allowed_service_origins": (
                            "Each allowed service origin must be an https://host[:port] or "
                            "http://host[:port] string."
                        )
                    }
                )
            try:
                normalized = normalize_site_url(entry)
            except ValueError:
                raise ValidationError(
                    {
                        "allowed_service_origins": (
                            f"Invalid service origin {entry!r}: expected https://host[:port] or "
                            "http://host[:port]."
                        )
                    }
                ) from None
            if urlsplit(normalized).path:
                raise ValidationError(
                    {
                        "allowed_service_origins": (
                            f"Invalid service origin {entry!r}: origins must not include a path."
                        )
                    }
                )
            if normalized not in seen:
                seen.add(normalized)
                normalized_origins.append(normalized)
        self.allowed_service_origins = normalized_origins

    @property
    def jwks_url(self) -> str:
        """Return the explicitly configured endpoint used for signature keys.

        Returns:
            The URL string for JWKS key retrieval.
        """
        return self.trusted_internal_jwks_url or self.platform_jwks_url


class RegistrationInvite(models.Model):
    """Single-use, staff-minted permission for one platform to register itself.

    Only the SHA-256 digest of the 256-bit token is stored. The URL carrying the token is shown
    once, when the invite is created.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    token_hash = models.CharField(max_length=64, unique=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="lti_registration_invites",
    )
    note = models.CharField(max_length=200, blank=True)
    # Paired with the registration on creation, so the LMS can use "Log in with your LMS".
    login_provider = models.ForeignKey(
        "identity.LoginProvider",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="registration_invites",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    registration = models.ForeignKey(
        LTIRegistration,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invites",
    )

    class Meta:
        ordering = ("-created_at",)

    def __str__(self) -> str:
        """Return a safe description that never includes the token or its digest."""
        return f"Registration invite {self.id}" + (f" ({self.note})" if self.note else "")

    @property
    def is_consumed(self) -> bool:
        """Check whether the invite has been used.

        Returns:
            True if consumed_at is set, False otherwise.
        """
        return self.consumed_at is not None

    @property
    def is_expired(self) -> bool:
        """Check whether the invite has expired.

        Returns:
            True if expires_at is in the past, False otherwise.
        """
        return timezone.now() >= self.expires_at

    @property
    def is_valid(self) -> bool:
        """Check whether the invite can still be used.

        Returns:
            True if unconsumed and unexpired, False otherwise.
        """
        return not self.is_consumed and not self.is_expired


class LTIDeployment(models.Model):
    """Deployment of an LTI registration to a specific tool consumer instance."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    registration = models.ForeignKey(
        LTIRegistration, on_delete=models.PROTECT, related_name="deployments"
    )
    deployment_id = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("registration", "deployment_id"),
                name="lti_deployment_registration_id_unique",
            )
        ]
        ordering = ("registration", "deployment_id")

    def __str__(self) -> str:
        """Return string representation of the LTI deployment."""
        return f"{self.registration} / {self.deployment_id}"


class LTIIdentity(models.Model):
    """A platform subject mapping; email is intentionally not part of the key."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    registration = models.ForeignKey(
        LTIRegistration, on_delete=models.PROTECT, related_name="identities"
    )
    subject = models.CharField(max_length=512)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="lti_identities"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("registration", "subject"),
                name="lti_identity_registration_subject_unique",
            )
        ]
        ordering = ("registration", "subject")

    def __str__(self) -> str:
        """Return string representation of the LTI identity."""
        return f"{self.registration} identity for {self.user_id}"


class LTIContext(models.Model):
    """LTI Context representing a course, group, or learning space."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    deployment = models.ForeignKey(LTIDeployment, on_delete=models.PROTECT, related_name="contexts")
    context_id = models.CharField(max_length=512)
    lms_course_id = models.CharField(max_length=255, blank=True, default="")
    title = models.CharField(max_length=500, blank=True)
    label = models.CharField(max_length=255, blank=True)
    context_type = models.JSONField(default=list, blank=True)
    nrps_memberships_url = models.URLField(max_length=1000, blank=True, default="")
    nrps_versions = models.JSONField(default=list, blank=True)
    ags_lineitems_url = models.URLField(max_length=1000, blank=True, default="")
    ags_scopes = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("deployment", "context_id"),
                name="lti_context_deployment_id_unique",
            )
        ]
        ordering = ("deployment", "context_id")

    def __str__(self) -> str:
        """Return string representation of the LTI context."""
        return self.title or self.label or self.context_id


class OIDCLoginAttempt(models.Model):
    """Short-lived OIDC transaction; only digests of browser secrets are stored."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    registration = models.ForeignKey(
        LTIRegistration, on_delete=models.PROTECT, related_name="login_attempts"
    )
    state_hash = models.CharField(max_length=64, unique=True)
    nonce_hash = models.CharField(max_length=64)
    browser_binding_hash = models.CharField(max_length=64)
    expected_target = models.CharField(max_length=2048)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=("registration", "expires_at"), name="lti_attempt_expiry_idx"),
        ]
        ordering = ("-created_at",)

    def __str__(self) -> str:
        """Return string representation of the OIDC login attempt."""
        return f"OIDC attempt for {self.registration}"


class LaunchGrant(models.Model):
    """Session-bound, revocable authority produced by a validated resource launch."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="lti_launch_grants"
    )
    session_key = models.CharField(max_length=128)  # sha256 hex of the Django session key
    registration = models.ForeignKey(
        LTIRegistration, on_delete=models.PROTECT, related_name="launch_grants"
    )
    deployment = models.ForeignKey(
        LTIDeployment, on_delete=models.PROTECT, related_name="launch_grants"
    )
    context = models.ForeignKey(
        LTIContext,
        on_delete=models.PROTECT,
        related_name="launch_grants",
        null=True,
        blank=True,
    )
    resource_link_id = models.CharField(max_length=512)
    recognized_roles = models.JSONField(default=list)
    return_url = models.CharField(max_length=2048, blank=True, default="")
    issued_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    elevated_role_expires_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=("session_key", "revoked_at"), name="lti_grant_session_idx"),
            models.Index(fields=("user", "expires_at"), name="lti_grant_user_expiry_idx"),
        ]
        ordering = ("-issued_at",)

    def __str__(self) -> str:
        """Return string representation of the launch grant."""
        return f"Launch grant for {self.user_id}"

    @property
    def is_revoked(self) -> bool:
        """Check whether the launch grant has been revoked.

        Returns:
            True if revoked, False otherwise.
        """
        return self.revoked_at is not None


# The display name of a launch that says nothing about the learner's name.
NAMELESS_LEARNER = "LTI user"


class PendingLaunch(models.Model):
    """Short-lived pending LTI resource launch awaiting navigation or identity completion."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    token_hash = models.CharField(max_length=64, unique=True)
    correlation_hash = models.CharField(max_length=64)
    registration = models.ForeignKey(
        LTIRegistration, on_delete=models.CASCADE, related_name="pending_launches"
    )
    deployment = models.ForeignKey(
        LTIDeployment, on_delete=models.CASCADE, related_name="pending_launches"
    )
    subject = models.CharField(max_length=512)
    lms_user_id = models.CharField(max_length=255, blank=True, default="")
    context = models.ForeignKey(
        LTIContext,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="pending_launches",
    )
    resource_link_id = models.CharField(max_length=512)
    recognized_roles = models.JSONField(default=list)
    display_name = models.CharField(max_length=255, blank=True)
    email = models.CharField(max_length=255, blank=True, default="")
    document_target = models.CharField(max_length=50, default="window")
    message_type = models.CharField(max_length=64, default="LtiResourceLinkRequest")
    engage_target = models.CharField(max_length=64, blank=True, default="")
    deep_linking = models.JSONField(null=True, blank=True)
    return_url = models.CharField(max_length=2048, blank=True, default="")
    ags_lineitem_url = models.URLField(max_length=1000, blank=True, default="")
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=("expires_at",), name="lti_pending_expires_idx"),
        ]
        ordering = ("-created_at",)

    def __str__(self) -> str:
        """Return string representation of the pending launch."""
        return f"Pending launch for {self.registration} ({self.subject})"

    @property
    def is_consumed(self) -> bool:
        """Check whether this pending launch has been consumed.

        Returns:
            True if consumed_at is set, False otherwise.
        """
        return self.consumed_at is not None

    @property
    def is_expired(self) -> bool:
        """Check whether this pending launch has expired.

        Returns:
            True if expires_at is in the past, False otherwise.
        """
        return timezone.now() >= self.expires_at

    @property
    def is_valid(self) -> bool:
        """Check whether this pending launch is active and unconsumed.

        Returns:
            True if unconsumed and unexpired, False otherwise.
        """
        return not self.is_consumed and not self.is_expired


class ToolKey(models.Model):
    """RSA 2048 signing key used for outgoing LTI 1.3 messages, deep linking, and JWKS."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kid = models.CharField(max_length=64, unique=True)
    # Fernet token from engage.secret_store, blank once the key is retired. Read it only through
    # tool_keys.signing_key.
    private_key_encrypted = models.TextField(blank=True, default="", editable=False)
    public_jwk = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    activated_at = models.DateTimeField(null=True, blank=True)
    retired_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["is_active"],
                condition=models.Q(is_active=True),
                name="lti_tool_key_single_active",
            )
        ]
        ordering = ("-activated_at", "-created_at")

    def __str__(self) -> str:
        """Return safe string representation of the tool key without secret material."""
        return f"ToolKey {self.kid}"

    def __repr__(self) -> str:
        """Return safe debugging representation of the tool key without secret material."""
        return (
            f"<ToolKey kid={self.kid!r} is_active={self.is_active} "
            f"activated_at={self.activated_at} retired_at={self.retired_at}>"
        )


class DeepLinkSession(models.Model):
    """Ephemeral session storing deep linking launch state awaiting instructor item selection."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="deep_link_sessions",
    )
    registration = models.ForeignKey(
        LTIRegistration, on_delete=models.CASCADE, related_name="deep_link_sessions"
    )
    deployment = models.ForeignKey(
        LTIDeployment, on_delete=models.CASCADE, related_name="deep_link_sessions"
    )
    context = models.ForeignKey(
        LTIContext,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="deep_link_sessions",
    )
    return_url = models.URLField(max_length=1000)
    data = models.TextField(blank=True)
    signed_jwt = models.TextField(blank=True, default="")
    accept_multiple = models.BooleanField(default=False)
    accept_lineitem = models.BooleanField(default=False)
    # Framed picker (stage 7.6): the session is reached through a single-use bearer token whose
    # sha256 is stored here, no browser session is written, and `user` is null when the LTI
    # subject has no Engage identity yet.
    framed = models.BooleanField(default=False)
    token_hash = models.CharField(max_length=64, unique=True, null=True, blank=True, default=None)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=("user", "expires_at"), name="lti_dl_user_expires_idx"),
        ]

    def __str__(self) -> str:
        """Return string representation of the deep link session."""
        return f"DeepLinkSession for {self.user_id} ({self.id})"

    @property
    def is_consumed(self) -> bool:
        """Check whether this session has been consumed.

        Returns:
            True if consumed_at is set, False otherwise.
        """
        return self.consumed_at is not None

    @property
    def is_expired(self) -> bool:
        """Check whether this session has expired.

        Returns:
            True if expires_at is in the past, False otherwise.
        """
        return timezone.now() >= self.expires_at

    @property
    def is_valid(self) -> bool:
        """Check whether this session is active and unconsumed.

        Returns:
            True if unconsumed and unexpired, False otherwise.
        """
        return not self.is_consumed and not self.is_expired


class ConnectAssertion(models.Model):
    """A used ``jti`` of a platform-signed connect assertion, kept to refuse replays."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    registration = models.ForeignKey(
        LTIRegistration, on_delete=models.CASCADE, related_name="connect_assertions"
    )
    jti_hash = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("registration", "jti_hash"), name="lti_connect_assertion_jti_unique"
            )
        ]
        indexes = [models.Index(fields=("expires_at",), name="lti_connect_assertion_exp_idx")]

    def __str__(self) -> str:
        """Return a short description without the token id."""
        return f"Connect assertion for {self.registration_id}"


class EventLineItem(models.Model):
    """Per-context AGS 2.0 gradebook line item linked to an Engage event."""

    class Status(models.TextChoices):
        """Line item lifecycle state."""

        PENDING_LINK = "pending_link", "Pending link"
        ACTIVE = "active", "Active"
        DISABLED = "disabled", "Disabled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event = models.ForeignKey(
        "events.Event",
        on_delete=models.PROTECT,
        related_name="lti_line_items",
    )
    context = models.ForeignKey(
        LTIContext,
        on_delete=models.PROTECT,
        related_name="event_line_items",
    )
    resource_link_id = models.CharField(max_length=512, blank=True, default="")
    lineitem_url = models.URLField(max_length=1000, blank=True, default="")
    label = models.CharField(max_length=255, blank=True, default="")
    score_maximum = models.FloatField(default=1.0)
    resource_id = models.CharField(max_length=255, blank=True, default="")
    tag = models.CharField(max_length=255, default="attendance")
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING_LINK,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="created_lti_line_items",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("event", "context", "resource_link_id"),
                name="lti_event_line_item_event_ctx_link_uniq",
            )
        ]
        ordering = ("-created_at", "id")

    def __str__(self) -> str:
        """Return string representation of the event line item."""
        return f"{self.label or self.event_id} ({self.context_id}, {self.status})"


class AgsScoreJob(models.Model):
    """Coalesced, monotonic AGS 2.0 gradebook score passback queue entry."""

    class TargetState(models.TextChoices):
        """Attendance score state to deliver to the LMS gradebook."""

        PRESENT = "present", "Present"
        VOIDED = "voided", "Voided"

    class Status(models.TextChoices):
        """Delivery queue status choices."""

        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Skipped"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    line_item = models.ForeignKey(
        EventLineItem,
        on_delete=models.CASCADE,
        related_name="score_jobs",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ags_score_jobs",
    )
    revision = models.PositiveIntegerField(default=1)
    target_state = models.CharField(max_length=16, choices=TargetState.choices)
    event_timestamp = models.DateTimeField()
    observed_at = models.DateTimeField(default=timezone.now)
    last_sent_timestamp = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.QUEUED,
    )
    not_before = models.DateTimeField(default=timezone.now)
    attempts = models.PositiveSmallIntegerField(default=0)
    claimed_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=64, blank=True, default="")
    error_detail = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("line_item", "user"),
                name="lti_ags_score_job_item_user_uniq",
            )
        ]
        indexes = [
            models.Index(fields=("status", "not_before"), name="lti_ags_job_status_nb_idx"),
        ]
        ordering = ("not_before", "created_at", "id")

    def __str__(self) -> str:
        """Return safe string representation of the AGS score job."""
        return f"AgsScoreJob {self.id} [{self.target_state}] ({self.status})"
