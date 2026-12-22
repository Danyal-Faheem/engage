"""Data models for LMS connectors, mirrored course structures, rosters, and sync jobs."""

from __future__ import annotations

import datetime
import re
import uuid
from typing import Any

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from engage.http_guard import GuardError, normalize_site_url, parse_target
from engage.identity.models import LoginProvider, validate_secret_env_name
from engage.secret_store import describe_secret_source, resolve_client_secret

EXTERNAL_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:_-]*$")
NATIVE_LOGIN_PROVIDER_KINDS = LoginProvider.LMS_KINDS


def validate_internal_url(value: str) -> None:
    """Accept the internal URLs that the request guard accepts, and no others.

    Args:
        value: The URL to check.

    Raises:
        ValidationError: If no connector request could use the URL.
    """
    try:
        normalize_site_url(value)
        parse_target(value, allow_http=True)
    except (GuardError, ValueError):
        raise ValidationError(
            "Enter an http:// or https:// URL, without a user name, a query or a dot at the end "
            "of the host name."
        ) from None


class InternalURLFormField(forms.URLField):
    """Form field for ``InternalURLField``."""

    default_validators = [validate_internal_url]


class InternalURLField(models.URLField):
    """URL of a server on Engage's own network, such as ``http://lms:8000``.

    Django's own URL check refuses a host without a dot, which is what container networks use.
    Migrations see a plain ``URLField``, because the column is the same.
    """

    default_validators = [validate_internal_url]

    def formfield(self, *args: Any, **kwargs: Any) -> Any:
        """Build the form field with the same check.

        Args:
            *args: Positional options for the form field.
            **kwargs: Options for the form field.

        Returns:
            The form field.
        """
        return super().formfield(*args, **{"form_class": InternalURLFormField, **kwargs})

    def deconstruct(self) -> Any:
        """Describe the field to migrations as a plain ``URLField``.

        Returns:
            The name, import path, positional and keyword arguments.
        """
        name, _path, args, kwargs = super().deconstruct()
        return name, "django.db.models.URLField", args, kwargs


class Connector(models.Model):
    """Configuration for an LMS instance connection (e.g. Open edX)."""

    class Kind(models.TextChoices):
        """Supported LMS platform types."""

        OPENEDX = "openedx", "Open edX"
        MOODLE = "moodle", "Moodle"
        CANVAS = "canvas", "Canvas"
        LTI_NRPS = "lti_nrps", "LTI Advantage (NRPS)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=32, choices=Kind.choices, default=Kind.OPENEDX)
    name = models.CharField(max_length=120)
    login_provider = models.ForeignKey(
        "identity.LoginProvider",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="connectors",
        help_text=(
            "External user ID namespace for identity linking. May be empty only for an LMS "
            "whose LTI subject is its user id (Moodle); the LTI registration then links users."
        ),
    )
    registration = models.ForeignKey(
        "lti.LTIRegistration",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="connectors",
        help_text="Associated LTI registration for course context linking.",
    )
    external_account_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="Canvas account ID for catalogue sync; blank selects the root account.",
    )
    base_url = models.URLField(
        max_length=500,
        blank=True,
        default="",
        help_text="Public LMS base URL.",
    )
    internal_base_url = InternalURLField(
        max_length=500,
        blank=True,
        help_text="Internal network LMS base URL if differing from public base URL.",
    )
    client_id = models.CharField(
        max_length=255,
        blank=True,
        help_text="OAuth client id; may be blank for Moodle, whose web-service token needs none.",
    )
    client_secret_env = models.CharField(
        max_length=120,
        blank=True,
        help_text="Environment variable holding the client secret. Wins over a stored secret.",
    )
    client_secret_encrypted = models.TextField(
        blank=True,
        default="",
        editable=False,
        help_text="Client secret or token stored encrypted (set by the Moodle connect wizard).",
    )
    enabled = models.BooleanField(default=True)
    disabled_by_platform_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "Set when a platform disconnect turned this connector off. A later connect push "
            "re-enables it. Cleared by any staff change to enabled."
        ),
    )
    sync_interval = models.DurationField(
        default=datetime.timedelta(hours=6),
        help_text="Interval between periodic synchronizations.",
    )
    auto_track_launched_courses = models.BooleanField(
        default=True,
        help_text="Whether courses seen during LTI launches are automatically tracked.",
    )
    create_course_spaces = models.BooleanField(
        default=True,
        help_text="Whether to create dedicated organization spaces for courses.",
    )
    create_group_spaces = models.BooleanField(
        default=True,
        help_text="Whether to create dedicated organization spaces for groups.",
    )
    course_staff_manage_spaces = models.BooleanField(
        default=True,
        help_text="Whether teaching staff automatically manage course spaces.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("kind", "base_url"),
                condition=~models.Q(kind="lti_nrps"),
                name="connectors_connector_kind_base_url_uniq",
            ),
            models.UniqueConstraint(
                fields=("kind", "registration"),
                condition=models.Q(kind="lti_nrps", registration__isnull=False),
                name="connectors_connector_nrps_reg_uniq",
            ),
            models.CheckConstraint(
                condition=~models.Q(kind="lti_nrps") | models.Q(registration__isnull=False),
                name="connectors_connector_nrps_requires_reg",
            ),
            models.CheckConstraint(
                condition=~models.Q(kind="lti_nrps") | models.Q(login_provider__isnull=True),
                name="connectors_connector_nrps_no_login_provider",
            ),
        ]

    def __str__(self) -> str:
        """Return human-readable representation without secrets."""
        return f"{self.name} ({self.get_kind_display()})"

    def __repr__(self) -> str:
        """Return debug representation without leaking secret values or env keys."""
        return f"<Connector: {self.name} [{self.kind}] ({self.id})>"

    def clean(self) -> None:
        """Normalize URLs and validate connector linking and secret configuration.

        Raises:
            ValidationError: If connector configuration or secret env name is invalid.
        """
        super().clean()
        self.external_account_id = (self.external_account_id or "").strip()
        if self.external_account_id and self.kind != self.Kind.CANVAS:
            raise ValidationError(
                {"external_account_id": "An external account ID is only valid for Canvas."}
            )
        if self.external_account_id and not EXTERNAL_ID_PATTERN.fullmatch(self.external_account_id):
            raise ValidationError(
                {"external_account_id": "Use one alphanumeric ID segment with :, _ or - only."}
            )
        if self.kind == self.Kind.LTI_NRPS:
            if self.registration_id is None:
                raise ValidationError(
                    {"registration": "An LTI registration is required for an LTI NRPS connector."}
                )
            if self.login_provider_id is not None:
                raise ValidationError(
                    {
                        "login_provider": (
                            "An LTI NRPS connector cannot use a login provider; "
                            "users are linked via LTI identity."
                        )
                    }
                )
            if not self.base_url and self.registration is not None and self.registration.issuer:
                self.base_url = self.registration.issuer.rstrip("/")
            if self.base_url:
                self.base_url = self.base_url.rstrip("/")
            if self.internal_base_url:
                self.internal_base_url = self.internal_base_url.rstrip("/")
            if self.client_secret_env:
                self.client_secret_env = validate_secret_env_name(self.client_secret_env)
            return

        if not self.base_url:
            raise ValidationError({"base_url": "A base URL is required for this kind of LMS."})
        if self.kind in {self.Kind.OPENEDX, self.Kind.MOODLE, self.Kind.CANVAS}:
            login_provider = self.login_provider if self.login_provider_id else None
            if self.login_provider_id and (
                login_provider is None or login_provider.kind not in NATIVE_LOGIN_PROVIDER_KINDS
            ):
                raise ValidationError(
                    {
                        "login_provider": (
                            "A native connector must use an LMS-native LoginProvider; "
                            "institutional providers attach through an LTI registration."
                        )
                    }
                )
        if self.login_provider_id is None:
            self._require_lti_linking()
        self._require_https_for_token_connectors()
        self._require_lti_registration_on_same_site()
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

    def _require_lti_linking(self) -> None:
        """Check that a connector without a login provider can link users through LTI.

        Raises:
            ValidationError: If the adapter does not declare that the LTI subject is the LMS
                user id, or no LTI registration is set to carry the identities.
        """
        from engage.connectors.adapters import Capability, get_adapter

        try:
            capabilities = get_adapter(self).capabilities()
        except ValueError:
            capabilities = frozenset()
        if Capability.LTI_SUBJECT_IS_USER_ID not in capabilities:
            raise ValidationError(
                {"login_provider": "A login provider is required for this kind of LMS."}
            )
        if self.registration_id is None:
            raise ValidationError(
                {"registration": "An LTI registration is required when there is no login provider."}
            )

    def _require_lti_registration_on_same_site(self) -> None:
        """Check that the LTI registration belongs to the LMS this connector reads.

        LTI-identity linking treats the LTI subject as the connector's user id, which only holds
        when both come from the same site. Attaching site A's registration to site B's connector
        would link A's user 5 to B's roster id 5.

        Raises:
            ValidationError: If the registration issuer and the base URL do not match.
        """
        from engage.connectors.adapters import Capability, get_adapter

        registration = self.registration
        if registration is None or not self.base_url:
            return
        try:
            capabilities = get_adapter(self).capabilities()
        except ValueError:
            return
        if Capability.LTI_SUBJECT_IS_USER_ID not in capabilities:
            return
        try:
            same = normalize_site_url(registration.issuer) == normalize_site_url(self.base_url)
        except ValueError:
            same = False
        if not same:
            raise ValidationError(
                {
                    "registration": (
                        "The LTI registration issuer must match the connector base URL, "
                        "otherwise users of two sites would be mixed up."
                    )
                }
            )

    def _require_https_for_token_connectors(self) -> None:
        """Require HTTPS for Moodle and Canvas connectors outside DEBUG.

        Raises:
            ValidationError: If a Moodle or Canvas URL is not https and DEBUG is off.
        """
        if self.kind not in {self.Kind.MOODLE, self.Kind.CANVAS} or settings.DEBUG:
            return
        for field, value in (
            ("base_url", self.base_url),
            ("internal_base_url", self.internal_base_url),
        ):
            if value and not value.lower().startswith("https://"):
                raise ValidationError(
                    {field: ("This connector must use https because its access token is a secret.")}
                )

    @property
    def client_secret(self) -> str:
        """Resolve the client secret: the named environment variable, else the stored value.

        Returns:
            The secret, or an empty string if none is available.
        """
        return resolve_client_secret(
            self.client_secret_env, self.client_secret_encrypted, owner=f"connector {self.pk}"
        )

    @property
    def secret_source(self) -> str:
        """Describe where the secret comes from, without revealing it.

        Returns:
            ``"environment"``, ``"database"``, ``"blocked"`` or ``"none"``.
        """
        return describe_secret_source(self.client_secret_env, self.client_secret_encrypted)


class Course(models.Model):
    """Mirror model representing an upstream LMS course."""

    class Status(models.TextChoices):
        """Course lifecycle status choices."""

        ACTIVE = "active", "Active"
        MISSING = "missing", "Missing"
        ARCHIVED = "archived", "Archived"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    connector = models.ForeignKey(
        Connector,
        on_delete=models.PROTECT,
        related_name="courses",
    )
    external_id = models.CharField(
        max_length=255,
        help_text="Opaque upstream LMS course identifier.",
    )
    title = models.CharField(max_length=500, blank=True)
    short_code = models.CharField(max_length=255, blank=True)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    tracked = models.BooleanField(
        default=False,
        help_text="Whether synchronization is enabled for this course.",
    )
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    missing_since = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp when course was first missing from upstream.",
    )
    lti_context = models.OneToOneField(
        "lti.LTIContext",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="course",
    )
    space = models.OneToOneField(
        "organizations.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="course",
    )
    synced_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("title", "external_id", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("connector", "external_id"),
                name="connectors_course_connector_external_id_uniq",
            )
        ]
        indexes = [
            models.Index(
                fields=("tracked", "synced_at"),
                name="connectors_course_tracked_sync",
            )
        ]

    def __str__(self) -> str:
        """Return human-readable representation."""
        label = self.title or self.short_code or self.external_id
        return f"{label} ({self.connector.name})"


class CourseGroup(models.Model):
    """Mirror model for upstream course cohorts, teams, sections, or groups."""

    class Kind(models.TextChoices):
        """Course group classification."""

        SECTION = "section", "Section"
        COHORT = "cohort", "Cohort"
        TEAM = "team", "Team"
        GROUP = "group", "Group"
        GROUPING = "grouping", "Grouping"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    course = models.ForeignKey(
        Course,
        on_delete=models.CASCADE,
        related_name="groups",
    )
    kind = models.CharField(max_length=32, choices=Kind.choices)
    external_id = models.CharField(max_length=255)
    name = models.CharField(max_length=255)
    space = models.OneToOneField(
        "organizations.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="course_group",
    )
    synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("course", "name", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("course", "kind", "external_id"),
                name="connectors_course_group_uniq",
            )
        ]

    def __str__(self) -> str:
        """Return human-readable representation."""
        course_name = self.course.short_code or self.course.external_id
        return f"{self.name} [{self.get_kind_display()}] ({course_name})"


class SiteGroup(models.Model):
    """Mirror of a site-level group that is not tied to one course, such as a Moodle cohort.

    Only groups staff mark as tracked get members mirrored (data minimisation).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    connector = models.ForeignKey(
        Connector,
        on_delete=models.PROTECT,
        related_name="site_groups",
    )
    external_id = models.CharField(max_length=255)
    name = models.CharField(max_length=255)
    tracked = models.BooleanField(
        default=False,
        help_text="Staff opt-in: only tracked groups have members mirrored and a space.",
    )
    space = models.OneToOneField(
        "organizations.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="site_group",
    )
    synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("connector", "name", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("connector", "external_id"),
                name="connectors_site_group_uniq",
            )
        ]

    def __str__(self) -> str:
        """Return human-readable representation."""
        return f"{self.name} ({self.connector.name})"


class ExternalUser(models.Model):
    """Mirror record for an upstream LMS user discovered in rosters."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    connector = models.ForeignKey(
        Connector,
        on_delete=models.PROTECT,
        related_name="external_users",
    )
    external_user_id = models.CharField(
        max_length=512,
        help_text="Opaque LMS user identifier.",
    )
    username = models.CharField(
        max_length=255,
        blank=True,
        help_text="Roster join key only; never displayed or used to link Engage accounts.",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="external_users",
        help_text="Linked Engage user account, set only via ProviderAccount.",
    )
    last_seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("connector", "external_user_id", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("connector", "external_user_id"),
                name="connectors_extuser_conn_extid_uniq",
            )
        ]
        indexes = [
            models.Index(
                fields=("connector", "username"),
                name="connectors_extuser_conn_user",
            )
        ]

    def __str__(self) -> str:
        """Return human-readable representation."""
        return f"ExternalUser {self.external_user_id} ({self.connector.name})"


class Enrollment(models.Model):
    """Mirror record for a user's enrollment in a course."""

    class Role(models.TextChoices):
        """Enrollment role choices."""

        LEARNER = "learner", "Learner"
        TEACHING_STAFF = "teaching_staff", "Teaching Staff"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    course = models.ForeignKey(
        Course,
        on_delete=models.CASCADE,
        related_name="enrollments",
    )
    external_user = models.ForeignKey(
        ExternalUser,
        on_delete=models.CASCADE,
        related_name="enrollments",
    )
    role = models.CharField(max_length=32, choices=Role.choices)
    is_active = models.BooleanField(default=True)
    first_seen_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp when enrollment ended or disappeared.",
    )

    class Meta:
        ordering = ("course", "external_user", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("course", "external_user"),
                name="connectors_enrollment_course_extuser_uniq",
            )
        ]
        indexes = [
            models.Index(
                fields=("external_user", "is_active"),
                name="connectors_enroll_user_active",
            ),
            models.Index(
                fields=("course", "is_active"),
                name="connectors_enroll_course_act",
            ),
        ]

    def __str__(self) -> str:
        """Return human-readable representation."""
        course_name = self.course.short_code or self.course.external_id
        return f"{self.external_user.external_user_id} in {course_name} ({self.role})"


class CourseGroupMembership(models.Model):
    """Membership relationship connecting an enrollment to a course group."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey(
        CourseGroup,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    enrollment = models.ForeignKey(
        Enrollment,
        on_delete=models.CASCADE,
        related_name="group_memberships",
    )

    class Meta:
        ordering = ("group", "enrollment", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("group", "enrollment"),
                name="connectors_group_enrollment_uniq",
            )
        ]

    def __str__(self) -> str:
        """Return human-readable representation."""
        return f"GroupMembership {self.enrollment_id} in {self.group.name}"


class SiteGroupMembership(models.Model):
    """Membership of a mirrored external user in a tracked site group."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    site_group = models.ForeignKey(
        SiteGroup,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    external_user = models.ForeignKey(
        ExternalUser,
        on_delete=models.CASCADE,
        related_name="site_group_memberships",
    )

    class Meta:
        ordering = ("site_group", "external_user", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("site_group", "external_user"),
                name="connectors_site_group_member_uniq",
            )
        ]

    def __str__(self) -> str:
        """Return human-readable representation."""
        return f"SiteGroupMembership {self.external_user_id} in {self.site_group_id}"


class Program(models.Model):
    """Staff-defined aggregation of courses."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    courses = models.ManyToManyField(Course, blank=True, related_name="programs")
    space = models.OneToOneField(
        "organizations.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="program",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="created_programs",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "id")

    def __str__(self) -> str:
        """Return human-readable representation."""
        return self.name


class SyncJob(models.Model):
    """PostgreSQL-compatible job queue entry for connector synchronization."""

    class Reason(models.TextChoices):
        """Sync trigger reason choices."""

        SCHEDULE = "schedule", "Schedule"
        LAUNCH = "launch", "Launch"
        MANUAL = "manual", "Manual"
        NUDGE = "nudge", "Nudge"

    class Status(models.TextChoices):
        """Job lifecycle status choices."""

        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Skipped"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    connector = models.ForeignKey(
        Connector,
        on_delete=models.CASCADE,
        related_name="sync_jobs",
    )
    course = models.ForeignKey(
        Course,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="sync_jobs",
        help_text="Specific course to sync, or null for catalogue/discovery jobs.",
    )
    program = models.ForeignKey(
        Program,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="sync_jobs",
        help_text="Program to reconcile, or null.",
    )
    reason = models.CharField(max_length=32, choices=Reason.choices)
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.QUEUED,
    )
    not_before = models.DateTimeField(default=timezone.now)
    attempts = models.PositiveSmallIntegerField(default=0)
    claimed_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=64, blank=True)
    error_detail = models.CharField(
        max_length=500,
        blank=True,
        help_text=(
            "Bounded, PII-free failure detail: HTTP status, endpoint template and exception "
            "class. Never tokens or user data."
        ),
    )
    counters = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("connector", "course", "program"),
                condition=models.Q(status="queued"),
                name="sync_job_queued_dedupe",
                nulls_distinct=False,
            )
        ]
        indexes = [
            models.Index(
                fields=("status", "not_before"),
                name="connectors_syncjob_stat_notbef",
            )
        ]

    def __str__(self) -> str:
        """Return human-readable representation."""
        target = (
            self.course.short_code or self.course.external_id
            if self.course
            else (self.program.name if self.program else "catalogue")
        )
        return f"SyncJob {self.id} [{self.connector.name}:{target}] ({self.status})"
