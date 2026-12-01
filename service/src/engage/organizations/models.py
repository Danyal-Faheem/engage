"""Models for campus organizations, memberships, and course context links."""

from __future__ import annotations

import uuid
from datetime import date

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator
from django.db import models
from django.utils import timezone

# Limits for announcement text. The service and the API check them; the model validator backs up.
ANNOUNCEMENT_TITLE_MAX_LENGTH = 200
ANNOUNCEMENT_BODY_MAX_LENGTH = 5000
# Limits for an officer position's title and its handover notes.
OFFICER_POSITION_TITLE_MAX_LENGTH = 120
HANDOVER_NOTES_MAX_LENGTH = 5000


class Organization(models.Model):
    """Campus organization, club, or student society."""

    class Kind(models.TextChoices):
        """Organization classification kind."""

        CLUB = "club", "Club"
        COURSE_SPACE = "course_space", "Course Space"

    class Visibility(models.TextChoices):
        """Organization visibility choices."""

        LISTED = "listed", "Listed"
        UNLISTED = "unlisted", "Unlisted"

    class Status(models.TextChoices):
        """Organization status choices."""

        ACTIVE = "active", "Active"
        ARCHIVED = "archived", "Archived"

    class MembershipPolicy(models.TextChoices):
        """Organization membership policy choices."""

        OPEN = "open", "Open"
        APPROVAL = "approval", "Approval required"
        CLOSED = "closed", "Closed"

    class Category(models.TextChoices):
        """Organization category choices."""

        ACADEMIC = "academic", "Academic"
        ENGINEERING_TECH = "engineering_tech", "Engineering & Tech"
        ARTS_MEDIA = "arts_media", "Arts & Media"
        SPORTS_WELLNESS = "sports_wellness", "Sports & Wellness"
        SOCIAL_COMMUNITY = "social_community", "Social & Community"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.SlugField(max_length=120, unique=True)
    name = models.CharField(max_length=255)
    kind = models.CharField(
        max_length=32,
        choices=Kind.choices,
        default=Kind.CLUB,
    )
    description = models.TextField(blank=True)
    category = models.CharField(
        max_length=32,
        choices=Category.choices,
        default=Category.ACADEMIC,
        blank=True,
    )
    tagline = models.CharField(max_length=255, blank=True)
    # An uploaded image takes precedence; the URL fields stay as fallbacks for existing clubs.
    logo = models.ForeignKey(
        "media.MediaAsset",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    cover = models.ForeignKey(
        "media.MediaAsset",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    logo_url = models.URLField(max_length=500, blank=True)
    cover_image_url = models.URLField(max_length=500, blank=True)
    contact_email = models.EmailField(max_length=254, blank=True)
    website_url = models.URLField(max_length=500, blank=True)
    visibility = models.CharField(
        max_length=16,
        choices=Visibility.choices,
        default=Visibility.LISTED,
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    membership_policy = models.CharField(
        max_length=16,
        choices=MembershipPolicy.choices,
        default=MembershipPolicy.OPEN,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_organizations",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "id")

    def __str__(self) -> str:
        """Return the organization name."""
        return self.name

    @property
    def is_archived(self) -> bool:
        """Check whether the organization is archived.

        Returns:
            True if status is archived, False otherwise.
        """
        return self.status == self.Status.ARCHIVED

    @property
    def resolved_logo_url(self) -> str:
        """Return the logo the site should show: the uploaded file, else the logo URL.

        Returns:
            A ``/media/`` (or storage) URL, the external logo URL, or an empty string.
        """
        logo = self.logo
        if logo is not None:
            return logo.url
        return self.logo_url

    @property
    def resolved_cover_image_url(self) -> str:
        """Return the cover the site should show: the uploaded file, else the cover URL.

        Returns:
            A ``/media/`` (or storage) URL, the external cover URL, or an empty string.
        """
        cover = self.cover
        if cover is not None:
            return cover.url
        return self.cover_image_url

    @property
    def logo_alt_text(self) -> str:
        """Return the alt text for the logo; uploaded logos default to the club name.

        Returns:
            The uploaded alt text or the club name, or an empty string when there is no logo.
        """
        if not self.resolved_logo_url:
            return ""
        logo = self.logo
        if logo is not None and logo.alt_text:
            return str(logo.alt_text)
        return self.name

    @property
    def cover_alt_text(self) -> str:
        """Return the alt text for the cover image.

        Returns:
            The uploaded alt text, or an empty string for a cover without an upload.
        """
        cover = self.cover
        if cover is not None:
            return str(cover.alt_text)
        return ""

    def clean(self) -> None:
        """Validate organization invariants before save.

        Raises:
            ValidationError: If attempting to create a new organization in archived status.
        """
        if self.status == self.Status.ARCHIVED and not self.pk:
            raise ValidationError("An organization cannot be created archived.")


class Membership(models.Model):
    """Membership relationship between a user and an organization."""

    class Role(models.TextChoices):
        """Membership role choices."""

        MEMBER = "member", "Member"
        OFFICER = "officer", "Officer"

    class State(models.TextChoices):
        """Membership lifecycle state choices."""

        PENDING = "pending", "Pending"
        ACTIVE = "active", "Active"
        DECLINED = "declined", "Declined"
        LEFT = "left", "Left"
        REMOVED = "removed", "Removed"

    Status = State

    class Origin(models.TextChoices):
        """Membership origin choices."""

        MANUAL = "manual", "Manual"
        SYNC = "sync", "Sync"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="memberships",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="organization_memberships",
    )
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.MEMBER)
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    origin = models.CharField(
        max_length=32,
        choices=Origin.choices,
        default=Origin.MANUAL,
    )
    # Copied from the position's title when a position is set, so every reader sees one title.
    officer_title = models.CharField(max_length=120, blank=True)
    # The seat this officer holds. All four seat fields are cleared when the member stops being an
    # officer (services.clear_officer_seat). A position delete is blocked while it is held.
    position = models.ForeignKey(
        "organizations.OfficerPosition",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="officer_memberships",
    )
    term = models.ForeignKey(
        "organizations.Term",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="officer_memberships",
    )
    starts_on = models.DateField(null=True, blank=True)
    # The last day of the seat. When this is blank, the term's last day ends the seat.
    ends_on = models.DateField(null=True, blank=True)
    decision_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="membership_decisions",
        null=True,
        blank=True,
    )
    decision_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="membership_removals",
        null=True,
        blank=True,
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    role_changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="membership_role_changes",
        null=True,
        blank=True,
    )
    role_changed_at = models.DateTimeField(null=True, blank=True)
    restored_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="membership_restorations",
        null=True,
        blank=True,
    )
    restored_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("organization__name", "user__display_name", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "user"),
                name="organizations_membership_org_user_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(role="member") | models.Q(state="active"),
                name="organizations_officer_membership_active",
            ),
        ]

    def __str__(self) -> str:
        """Return formatted representation of organization and user."""
        return f"{self.organization}: {self.user}"

    @property
    def is_active(self) -> bool:
        """Check whether the membership is active.

        Returns:
            True if state is active, False otherwise.
        """
        return self.state == self.State.ACTIVE

    @property
    def is_officer(self) -> bool:
        """Check whether the membership represents an active officer.

        Returns:
            True if membership is active and role is officer, False otherwise.
        """
        return self.is_active and self.role == self.Role.OFFICER

    @property
    def term_ends_on(self) -> date | None:
        """Return the last day of this officer's seat.

        Returns:
            The seat's own end date, else its term's last day, else None for an open-ended seat.
        """
        if self.ends_on is not None:
            return self.ends_on
        if self.term is not None:
            return self.term.ends_on
        return None


class ContextOrganization(models.Model):
    """Explicit discovery association between an LTI context and an organization."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    context = models.ForeignKey(
        "lti.LTIContext",
        on_delete=models.PROTECT,
        related_name="organization_associations",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="context_associations",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_context_organizations",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("context", "organization"),
                name="organizations_context_org_uniq",
            )
        ]

    def __str__(self) -> str:
        """Return formatted representation of context and organization."""
        return f"{self.context}: {self.organization}"


class Announcement(models.Model):
    """A plain-text update that officers post to a club's or course space's members.

    Removal is a soft delete, so the row stays for the audit trail. The inbox rows it produced are
    deleted when it is removed.
    """

    class Audience(models.TextChoices):
        """Who an announcement is for."""

        ALL_MEMBERS = "all_members", "All members"
        OFFICERS = "officers", "Officers only"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="announcements",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="announcements",
    )
    title = models.CharField(max_length=ANNOUNCEMENT_TITLE_MAX_LENGTH)
    body = models.TextField(validators=[MaxLengthValidator(ANNOUNCEMENT_BODY_MAX_LENGTH)])
    audience = models.CharField(
        max_length=16,
        choices=Audience.choices,
        default=Audience.ALL_MEMBERS,
    )
    published_at = models.DateTimeField(default=timezone.now)
    edited_at = models.DateTimeField(null=True, blank=True)
    removed_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="announcement_removals",
    )

    class Meta:
        ordering = ("-published_at", "-id")
        indexes = [
            models.Index(
                fields=("organization", "removed_at", "-published_at"),
                name="org_announcement_feed_idx",
            ),
        ]

    def __str__(self) -> str:
        """Return the title and organization name, without the body."""
        return f"{self.title} ({self.organization})"


class Follow(models.Model):
    """A signed-in user's follow of a club, which brings new-event notices without a membership."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="organization_follows",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="follows",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("user", "organization"),
                name="organizations_follow_user_org_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return the user and the club they follow."""
        return f"{self.user} follows {self.organization}"


class Term(models.Model):
    """A named academic term, such as Spring 2027, with inclusive first and last days.

    Staff maintain terms in the Django admin. ``clean`` refuses an end on or before the start and
    any overlap with another term, and the database refuses an end before the start.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120, unique=True)
    starts_on = models.DateField()
    ends_on = models.DateField()

    class Meta:
        ordering = ("-starts_on", "name", "id")
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_on__gt=models.F("starts_on")),
                name="organizations_term_ends_after_start",
            ),
        ]

    def __str__(self) -> str:
        """Return the term name."""
        return self.name

    def clean(self) -> None:
        """Check the date order and that the term does not overlap another term.

        Raises:
            ValidationError: If the end is not after the start, or the dates overlap a term.
        """
        super().clean()
        if self.starts_on is None or self.ends_on is None:
            return
        if self.ends_on <= self.starts_on:
            raise ValidationError({"ends_on": "The end date must be after the start date."})
        # Both ends are inclusive, so two terms that share a single day overlap.
        overlapping = Term.objects.filter(
            starts_on__lte=self.ends_on, ends_on__gte=self.starts_on
        ).exclude(pk=self.pk)
        if overlapping.exists():
            raise ValidationError("These dates overlap another term.")


class OfficerPosition(models.Model):
    """A named officer seat in a club, such as President, that an officer holds for a term.

    A club has at most one primary contact position, and each title is unique within its club.
    Handover notes are club data for the club's officers and campus staff only.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="officer_positions",
    )
    title = models.CharField(max_length=OFFICER_POSITION_TITLE_MAX_LENGTH)
    sort = models.PositiveIntegerField(default=0)
    is_primary_contact = models.BooleanField(default=False)
    handover_notes = models.TextField(
        blank=True,
        validators=[MaxLengthValidator(HANDOVER_NOTES_MAX_LENGTH)],
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("sort", "title", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "title"),
                name="organizations_position_title_uniq",
            ),
            models.UniqueConstraint(
                fields=("organization",),
                condition=models.Q(is_primary_contact=True),
                name="organizations_position_one_primary",
            ),
        ]

    def __str__(self) -> str:
        """Return the position title and club name."""
        return f"{self.title} ({self.organization})"
