"""Models for campus organizations, memberships, and course context links."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

# Limits for announcement text. The service and the API check them; the model validator backs up.
ANNOUNCEMENT_TITLE_MAX_LENGTH = 200
ANNOUNCEMENT_BODY_MAX_LENGTH = 5000
# Limits for an officer position's title and its handover notes.
OFFICER_POSITION_TITLE_MAX_LENGTH = 120
HANDOVER_NOTES_MAX_LENGTH = 5000
# Limits for a club application's purpose and advisor, and for a renewal or review comment.
CLUB_APPLICATION_PURPOSE_MAX_LENGTH = 2000
CLUB_APPLICATION_ADVISOR_MAX_LENGTH = 255
CLUB_REVIEW_COMMENT_MAX_LENGTH = 2000
# Limits for the links on a club profile: at most three, each with a short name and a URL.
CLUB_LINK_LIMIT = 3
CLUB_LINK_LABEL_MAX_LENGTH = 40
CLUB_LINK_URL_MAX_LENGTH = 500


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
        """Organization status choices.

        An inactive club is one whose annual renewal lapsed. It is hidden from the directory and
        its events, like an archived club, but its data is kept and its officers can renew it late.
        """

        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"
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
    meeting_info = models.CharField(max_length=160, blank=True)
    # Up to three {"label": str, "url": str} items, checked by services._clean_club_links.
    links = models.JSONField(default=list, blank=True)
    # Shown only to active members, officers and staff. See api.serializers.
    member_chat_url = models.URLField(max_length=500, blank=True)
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
        IMPORTED = "imported", "Imported"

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
    def is_imported_history(self) -> bool:
        """Check whether this row is still history from another system, as STILL_IMPORTED does.

        Returns:
            True for an imported row whose person did not join again in Engage.
        """
        return (
            self.origin == self.Origin.IMPORTED
            and self.decision_at is not None
            and self.decision_at <= self.created_at
        )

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


# A membership that is history from another system. Someone who joins again in Engage keeps the row
# and its origin, but then the join date is later than the row, so it is not history any more.
# ``Membership.is_imported_history`` says the same about one row.
STILL_IMPORTED = Q(origin=Membership.Origin.IMPORTED, decision_at__lte=F("created_at"))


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
    # Set when open reports auto-hide the update. Members and inboxes lose it until staff dismiss
    # the reports. Unlike removal, a hidden update can be restored.
    hidden_pending_review_at = models.DateTimeField(null=True, blank=True)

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
    # When the renewal window for this term opened. The worker sets it once; it is never edited.
    renewal_opened_at = models.DateTimeField(null=True, blank=True, editable=False)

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


class RecordShare(models.Model):
    """A revocable, expiring, read-only link to a student's involvement record.

    Only the SHA-256 digest of the link's token is stored. The raw token is shown once, when the
    link is created, so a lost link cannot be read back and must be replaced.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="record_shares",
    )
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    # Off unless the student asks for it: the link then leaves out unlisted clubs and members-only
    # events. See services.build_involvement_record.
    include_unlisted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "id")

    def __str__(self) -> str:
        """Return formatted representation of the record share owner."""
        return f"RecordShare for {self.user}"

    def is_live(self, now: datetime) -> bool:
        """Check whether the link is neither revoked nor past its expiry.

        Args:
            now: The instant to test against.

        Returns:
            True if the link still opens the record, False otherwise.
        """
        return self.revoked_at is None and self.expires_at > now

    @property
    def created_on(self) -> date:
        """Return the campus calendar day the link was created.

        Returns:
            The local date of ``created_at``.
        """
        return timezone.localdate(self.created_at)

    @property
    def expires_on(self) -> date:
        """Return the campus calendar day the link stops working.

        Returns:
            The local date of ``expires_at``.
        """
        return timezone.localdate(self.expires_at)


class OfficerTermRecord(models.Model):
    """A past officer seat, written when the seat is cleared, so the involvement record keeps it.

    A seat is cleared from its membership whenever it ends: the student steps down or leaves, the
    term ends, or staff demote them. The row keeps the title and the dates the seat was held. The
    involvement record reads it, and erasure deletes it.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="officer_term_records",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="officer_term_records",
    )
    # The term the seat was held for. The record groups by it, so a term whose dates later change
    # keeps its seats. Without a term, the record falls back to the day the seat started.
    term = models.ForeignKey(
        Term,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="officer_term_records",
    )
    title = models.CharField(max_length=OFFICER_POSITION_TITLE_MAX_LENGTH, blank=True)
    started_on = models.DateField()
    ended_on = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("started_on", "created_at", "id")

    def __str__(self) -> str:
        """Return the seat's title, club and dates."""
        return (
            f"{self.title or 'Officer'} ({self.organization}, {self.started_on} to {self.ended_on})"
        )


class OrganizationApplication(models.Model):
    """A student-proposed club, from a draft through staff review to an approved organization.

    The submitter and the founders must confirm before submission. A decision notifies the
    submitter, and approval creates the organization with the submitter as its officer.
    """

    class Status(models.TextChoices):
        """Application lifecycle states."""

        DRAFT = "draft", "Draft"
        SUBMITTED = "submitted", "Submitted"
        CHANGES_REQUESTED = "changes_requested", "Changes requested"
        APPROVED = "approved", "Approved"
        DECLINED = "declined", "Declined"

    # Statuses in which the club name and slug still reserve them against other applications.
    OPEN_STATUSES = (Status.DRAFT, Status.SUBMITTED, Status.CHANGES_REQUESTED)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    proposed_name = models.CharField(max_length=255)
    proposed_slug = models.SlugField(max_length=120)
    purpose = models.TextField(
        blank=True,
        validators=[MaxLengthValidator(CLUB_APPLICATION_PURPOSE_MAX_LENGTH)],
    )
    category = models.CharField(
        max_length=32,
        choices=Organization.Category.choices,
        default=Organization.Category.ACADEMIC,
        blank=True,
    )
    advisor_name = models.CharField(
        max_length=CLUB_APPLICATION_ADVISOR_MAX_LENGTH,
        blank=True,
    )
    advisor_email = models.EmailField(max_length=254, blank=True)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.DRAFT)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="club_applications",
    )
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="club_application_reviews",
    )
    review_comment = models.TextField(
        blank=True,
        validators=[MaxLengthValidator(CLUB_REVIEW_COMMENT_MAX_LENGTH)],
    )
    created_organization = models.ForeignKey(
        Organization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="club_applications",
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at", "id")
        # The name and web address of every open application are unique, ignoring case. The
        # database enforces it, so two applications that check at the same moment cannot both save.
        # The condition lists OPEN_STATUSES as literals, because Meta cannot see the class body.
        constraints = [
            models.UniqueConstraint(
                Lower("proposed_name"),
                condition=Q(status__in=("draft", "submitted", "changes_requested")),
                name="organizations_app_open_name_uniq",
            ),
            models.UniqueConstraint(
                Lower("proposed_slug"),
                condition=Q(status__in=("draft", "submitted", "changes_requested")),
                name="organizations_app_open_slug_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return the proposed club name and its status."""
        return f"{self.proposed_name} ({self.status})"


class ApplicationFounder(models.Model):
    """A person named as a founder of a club application.

    The submitter's own row is confirmed when the draft is created. Other founders confirm
    themselves, and submission counts only confirmed rows.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    application = models.ForeignKey(
        OrganizationApplication,
        on_delete=models.CASCADE,
        related_name="founders",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="club_application_founders",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("application", "user"),
                name="organizations_founder_app_user_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return the founder and the application they were added to."""
        return f"{self.user} for {self.application}"


class OrganizationRenewal(models.Model):
    """A club's renewal for one academic term, submitted by its officers and decided by staff.

    A club has at most one renewal per term. A declined renewal can be submitted again on the same
    row.
    """

    class Status(models.TextChoices):
        """Renewal lifecycle states."""

        SUBMITTED = "submitted", "Submitted"
        APPROVED = "approved", "Approved"
        DECLINED = "declined", "Declined"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="renewals",
    )
    term = models.ForeignKey(
        Term,
        on_delete=models.PROTECT,
        related_name="renewals",
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.SUBMITTED)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="club_renewals",
    )
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="club_renewal_reviews",
    )
    comment = models.TextField(
        blank=True,
        validators=[MaxLengthValidator(CLUB_REVIEW_COMMENT_MAX_LENGTH)],
    )
    submitted_at = models.DateTimeField(default=timezone.now)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-submitted_at", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "term"),
                name="organizations_renewal_org_term_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return the club, the term and the renewal status."""
        return f"{self.organization} for {self.term} ({self.status})"
