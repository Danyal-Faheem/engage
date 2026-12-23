"""DRF serializers for Engage models, public payloads, and write inputs."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.badges.models import BadgeAward
from engage.branding import PRESETS
from engage.connectors.models import Course, SiteGroup
from engage.events.models import (
    Attendance,
    Event,
    EventQuestion,
    EventReview,
    EventSeries,
    Registration,
    RegistrationAnswer,
)
from engage.events.recurrence import RecurrenceError, parse_rule
from engage.events.services import (
    REVIEW_COMMENT_MAX,
    can_manage_event,
    event_link,
    revealed_checkin_pin,
    viewer_waitlist_position,
    waitlist_position,
)
from engage.feedback.models import COMMENT_MAX
from engage.health.checklist import ITEM_STATES, MANUAL_KEYS, ItemStatus
from engage.health.models import RUN_STATES, HealthCheckRun
from engage.health.services import doc_url
from engage.identity.models import LoginProvider
from engage.imports.models import ImportBatch, ImportedSeat, ImportKind, ImportRow
from engage.imports.people import closed_sign_in
from engage.lti.models import LTIRegistration
from engage.media.models import MediaAsset
from engage.moderation.models import (
    REPORT_DETAILS_MAX_LENGTH,
    REPORT_NOTE_MAX_LENGTH,
    ContentReport,
)
from engage.notifications.models import Notification, NotificationKind
from engage.notifications.push import validate_push_endpoint, validate_subscription_keys
from engage.notifications.services import TRANSACTIONAL_KINDS
from engage.organizations.models import (
    ANNOUNCEMENT_BODY_MAX_LENGTH,
    ANNOUNCEMENT_TITLE_MAX_LENGTH,
    CLUB_APPLICATION_ADVISOR_MAX_LENGTH,
    CLUB_APPLICATION_PURPOSE_MAX_LENGTH,
    CLUB_LINK_LABEL_MAX_LENGTH,
    CLUB_LINK_LIMIT,
    CLUB_LINK_URL_MAX_LENGTH,
    CLUB_REVIEW_COMMENT_MAX_LENGTH,
    HANDOVER_NOTES_MAX_LENGTH,
    OFFICER_POSITION_TITLE_MAX_LENGTH,
    Announcement,
    ApplicationFounder,
    Membership,
    OfficerPosition,
    Organization,
    OrganizationApplication,
    OrganizationRenewal,
    Term,
)
from engage.organizations.services import (
    CLUB_LINKS_MESSAGE,
    RECORD_SHARE_EXPIRY_DAYS,
    _is_staff,
    announcement_can_edit,
    announcement_can_remove,
    can_appoint_officers,
    can_manage_organization,
    can_start_club_application,
    needs_primary_contact,
    organization_is_visible_to,
)


class UserMeSerializer(serializers.ModelSerializer):
    """Serializer for current authenticated user profile."""

    class Meta:
        model = User
        fields = ("id", "email", "display_name", "is_staff", "date_joined")
        read_only_fields = fields

    def to_representation(self, instance: User) -> dict[str, Any]:
        """Ensure erased tombstone accounts never leak email, staff status, or stale names."""
        data: dict[str, Any] = super().to_representation(instance)
        if getattr(instance, "deleted_at", None) is not None:
            data["email"] = None
            data["display_name"] = "Former member"
            data["is_staff"] = False
        return data


class CourseSpaceLinkSerializer(serializers.ModelSerializer):
    """Course space of a launch context's course, shown only when the viewer can see it."""

    class Meta:
        model = Organization
        fields = ("id", "slug", "name")
        read_only_fields = fields


class ManagedOrganizationSerializer(serializers.ModelSerializer):
    """Organization the viewer holds an officer role in, for the staff Manage menu."""

    class Meta:
        model = Organization
        fields = ("id", "slug", "name")
        read_only_fields = fields


class UserContextSerializer(serializers.Serializer):
    """One LTI launch context active in the current session."""

    id = serializers.UUIDField(read_only=True)
    title = serializers.CharField(read_only=True)
    label = serializers.CharField(read_only=True)  # type: ignore[assignment]
    elevated_until = serializers.DateTimeField(read_only=True, allow_null=True)
    course_space = CourseSpaceLinkSerializer(read_only=True, allow_null=True)
    course_access = serializers.ChoiceField(
        choices=("waiting", "unavailable"),
        read_only=True,
        allow_null=True,
        help_text=(
            "Why the course's own pages are closed to the user: waiting for the roster sync, or "
            "not added by it. Null when the user is in the course or there is nothing to wait for."
        ),
    )
    return_url = serializers.CharField(read_only=True, allow_null=True)


class AuthMeSerializer(UserMeSerializer):
    """Current user with the session's LTI launch contexts (GET /api/v1/auth/me/)."""

    context_id = serializers.UUIDField(read_only=True, allow_null=True)
    context_title = serializers.CharField(read_only=True, allow_null=True)
    contexts = UserContextSerializer(many=True, read_only=True)
    manages_organizations = ManagedOrganizationSerializer(many=True, read_only=True)
    can_start_club = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = (
            *UserMeSerializer.Meta.fields,
            "context_id",
            "context_title",
            "contexts",
            "manages_organizations",
            "can_start_club",
        )
        read_only_fields = fields

    def get_can_start_club(self, obj: User) -> bool:
        """Report whether this user may start a club application under the campus setting.

        Args:
            obj: The current user.

        Returns:
            True when applications are open to everyone, or the user is campus staff.
        """
        return can_start_club_application(obj)


class OrganizationShortSerializer(serializers.ModelSerializer):
    """Compact summary serializer for nested organization references."""

    logo_url = serializers.CharField(source="resolved_logo_url", read_only=True)

    class Meta:
        model = Organization
        fields = ("id", "slug", "name", "category", "logo_url", "kind")
        read_only_fields = fields


class CourseSummarySerializer(serializers.ModelSerializer):
    """Synced course that a course space mirrors. The code is the LMS course code."""

    code = serializers.CharField(source="short_code", read_only=True)

    class Meta:
        model = Course
        fields = ("id", "title", "code")
        read_only_fields = fields


class SiteGroupSummarySerializer(serializers.ModelSerializer):
    """Site-wide LMS group (a Moodle cohort) that a space mirrors. Name only, no LMS ids."""

    class Meta:
        model = SiteGroup
        fields = ("id", "name")
        read_only_fields = fields


def _caller_membership(obj: Organization) -> tuple[str | None, str | None]:
    """Read the caller's membership state and role annotated onto an organization.

    Args:
        obj: Organization annotated by OrganizationViewSet.

    Returns:
        Tuple of (membership state, membership role), both None without a membership.
    """
    return getattr(obj, "my_state", None), getattr(obj, "my_role", None)


class OrganizationFlagsSerializer(serializers.ModelSerializer):
    """Base organization serializer exposing the caller's membership flags.

    Querysets must be annotated with `active_member_count`, `my_state` and `my_role`
    (see OrganizationViewSet) so these fields never query per row.
    """

    member_count = serializers.IntegerField(source="active_member_count", read_only=True)
    is_member = serializers.SerializerMethodField()
    is_officer = serializers.SerializerMethodField()
    can_manage = serializers.SerializerMethodField()
    membership_status = serializers.SerializerMethodField()

    def get_is_member(self, obj: Organization) -> bool:
        """Check whether the requesting user is an active member.

        Args:
            obj: The Organization instance.

        Returns:
            True if the caller's membership is active, False otherwise.
        """
        state, _ = _caller_membership(obj)
        return state == Membership.State.ACTIVE

    def get_is_officer(self, obj: Organization) -> bool:
        """Check whether the requesting user is an active officer of the organization.

        Args:
            obj: The Organization instance.

        Returns:
            True if the caller is an active officer, False otherwise.
        """
        state, role = _caller_membership(obj)
        return state == Membership.State.ACTIVE and role == Membership.Role.OFFICER

    def get_can_manage(self, obj: Organization) -> bool:
        """Check whether the requesting user can manage the organization.

        Args:
            obj: The Organization instance.

        Returns:
            True if the caller is campus staff or an active officer, False otherwise.
        """
        request = self.context.get("request")
        is_staff = request is not None and _is_staff(request.user)
        return is_staff or self.get_is_officer(obj)

    def get_membership_status(self, obj: Organization) -> str | None:
        """Return the requesting user's membership state in the organization.

        Args:
            obj: The Organization instance.

        Returns:
            Membership state such as "active" or "pending", or None without a membership.
        """
        state, _ = _caller_membership(obj)
        return state


def _is_stored_link(item: object) -> bool:
    """Check whether a stored club link is a dict with text in its label and url.

    Args:
        item: One value from the club's stored links.

    Returns:
        True when the item can be shown as a link.
    """
    return (
        isinstance(item, dict)
        and isinstance(item.get("label"), str)
        and isinstance(item.get("url"), str)
    )


class ClubLinkListSerializer(serializers.ListSerializer[Any]):
    """Reports any problem with a club's links as the one plain sentence the service uses.

    DRF would otherwise nest errors by index, which the web client cannot show.
    """

    def to_representation(self, data: Any) -> list[Any]:
        """Serialize the stored links that are well formed, so one bad row cannot fail the page.

        The service checks links on every write, so a malformed value can only come from an old
        row or a direct database edit. Such rows are left out of the response.

        Args:
            data: The stored links, normally a list of dicts.

        Returns:
            The well-formed links in stored order, or an empty list when the value is not a list.
        """
        if not isinstance(data, list):
            return []
        return super().to_representation([item for item in data if _is_stored_link(item)])

    def to_internal_value(self, data: Any) -> Any:
        """Validate the links, replacing any DRF error with the shared plain message.

        Args:
            data: The submitted list of link objects.

        Returns:
            The validated list of links.

        Raises:
            ValidationError: With the club links message, when any link or the count is invalid.
        """
        if isinstance(data, list) and len(data) > CLUB_LINK_LIMIT:
            raise serializers.ValidationError(CLUB_LINKS_MESSAGE)
        try:
            return super().to_internal_value(data)
        except serializers.ValidationError as exc:
            raise serializers.ValidationError(CLUB_LINKS_MESSAGE) from exc


class ClubLinkSerializer(serializers.Serializer[dict[str, Any]]):
    """One link on a club profile: a short name and an https address."""

    # DRF's Field base class already defines `label`; the public API name must stay `label`.
    label = serializers.CharField(max_length=CLUB_LINK_LABEL_MAX_LENGTH)  # type: ignore[assignment]
    url = serializers.URLField(max_length=CLUB_LINK_URL_MAX_LENGTH)

    class Meta:
        list_serializer_class = ClubLinkListSerializer

    def to_internal_value(self, data: Any) -> dict[str, Any]:
        """Refuse an item with any key other than label and url, rather than dropping the key.

        This check reads the submitted item. DRF removes unknown keys before validate() runs, and a
        nested child serializer has no initial_data, so validate() cannot see them.

        Args:
            data: The submitted link object.

        Returns:
            The validated label and url.

        Raises:
            ValidationError: With the club links message, when the item has any other key.
        """
        if isinstance(data, dict) and set(data) - {"label", "url"}:
            raise serializers.ValidationError(CLUB_LINKS_MESSAGE)
        return super().to_internal_value(data)


class OrganizationListSerializer(OrganizationFlagsSerializer):
    """Serializer for organization catalog list items with member count and caller flags."""

    logo_url = serializers.CharField(source="resolved_logo_url", read_only=True)

    class Meta:
        model = Organization
        fields = (
            "id",
            "slug",
            "name",
            "category",
            "kind",
            "tagline",
            "meeting_info",
            "logo_url",
            "visibility",
            "status",
            "membership_policy",
            "member_count",
            "is_member",
            "is_officer",
            "can_manage",
            "membership_status",
        )
        read_only_fields = fields


class OrganizationDetailSerializer(OrganizationFlagsSerializer):
    """Detailed serializer for organization profile with caller membership flags."""

    course = CourseSummarySerializer(read_only=True, allow_null=True)
    site_group = SiteGroupSummarySerializer(read_only=True, allow_null=True)
    logo_url = serializers.CharField(source="resolved_logo_url", read_only=True)
    cover_image_url = serializers.CharField(source="resolved_cover_image_url", read_only=True)
    logo_alt_text = serializers.CharField(read_only=True)
    cover_alt_text = serializers.CharField(read_only=True)
    is_following = serializers.BooleanField(read_only=True)
    links = ClubLinkSerializer(many=True, read_only=True)
    member_chat_url = serializers.SerializerMethodField()
    can_appoint_officers = serializers.SerializerMethodField()
    needs_primary_contact = serializers.SerializerMethodField()

    class Meta:
        model = Organization
        fields = (
            "id",
            "slug",
            "name",
            "description",
            "category",
            "kind",
            "tagline",
            "meeting_info",
            "logo_url",
            "logo_alt_text",
            "cover_image_url",
            "cover_alt_text",
            "contact_email",
            "website_url",
            "links",
            "member_chat_url",
            "visibility",
            "status",
            "membership_policy",
            "created_at",
            "updated_at",
            "member_count",
            "is_member",
            "is_officer",
            "can_manage",
            "can_appoint_officers",
            "needs_primary_contact",
            "membership_status",
            "is_following",
            "course",
            "site_group",
        )
        read_only_fields = fields

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_member_chat_url(self, obj: Organization) -> str | None:
        """Return the group chat link for active members, officers and campus staff only.

        Args:
            obj: The Organization instance.

        Returns:
            The chat link, or None for everyone else and when the club has no chat link.
        """
        request = self.context.get("request")
        is_staff = request is not None and _is_staff(request.user)
        state, _ = _caller_membership(obj)
        if not (is_staff or state == Membership.State.ACTIVE):
            return None
        return obj.member_chat_url or None

    def get_can_appoint_officers(self, obj: Organization) -> bool:
        """Report whether the requesting user may appoint officers and end their seats here.

        Args:
            obj: The Organization instance.

        Returns:
            True for campus staff, and for the primary contact when the campus setting allows it.
        """
        return self.get_can_manage(obj) and can_appoint_officers(self.context["request"].user, obj)

    def get_needs_primary_contact(self, obj: Organization) -> bool:
        """Report whether a vacant primary contact seat leaves appointments to staff alone.

        Args:
            obj: The Organization instance.

        Returns:
            True for the club's managers while the primary contact could appoint officers but
            nobody holds that seat. Always False for everyone else.
        """
        return self.get_can_manage(obj) and needs_primary_contact(obj)


class OrganizationWriteSerializer(serializers.ModelSerializer):
    """Serializer for creating and updating organization profile data."""

    class Meta:
        model = Organization
        fields = (
            "slug",
            "name",
            "description",
            "category",
            "tagline",
            "logo_url",
            "cover_image_url",
            "contact_email",
            "website_url",
            "visibility",
            "membership_policy",
        )


class OrganizationUpdateSerializer(OrganizationWriteSerializer):
    """Update payload for an organization; ``logo_id`` and ``cover_id`` attach uploaded images."""

    logo_id = serializers.UUIDField(required=False, allow_null=True, write_only=True)
    cover_id = serializers.UUIDField(required=False, allow_null=True, write_only=True)
    links = ClubLinkSerializer(many=True, required=False)

    class Meta:
        model = Organization
        fields = [
            "slug",
            "name",
            "description",
            "category",
            "tagline",
            "meeting_info",
            "logo_url",
            "cover_image_url",
            "contact_email",
            "website_url",
            "links",
            "member_chat_url",
            "visibility",
            "membership_policy",
            "logo_id",
            "cover_id",
        ]


class MediaUploadRequestSerializer(serializers.Serializer[dict[str, Any]]):
    """Multipart fields for uploading a club logo or cover image."""

    organization = serializers.UUIDField()
    kind = serializers.ChoiceField(choices=MediaAsset.Kind.choices)
    file = serializers.FileField(allow_empty_file=False)
    alt_text = serializers.CharField(required=False, allow_blank=True, max_length=500)


class MediaAssetSerializer(serializers.ModelSerializer):
    """An uploaded image as returned to the officer who uploaded it."""

    url = serializers.CharField(read_only=True)

    class Meta:
        model = MediaAsset
        fields = (
            "id",
            "kind",
            "url",
            "content_type",
            "width",
            "height",
            "bytes",
            "alt_text",
            "created_at",
        )
        read_only_fields = fields


class MembershipSerializer(serializers.ModelSerializer):
    """Serializer for organization membership relationships."""

    organization = OrganizationShortSerializer(read_only=True)
    user = UserMeSerializer(read_only=True)
    term_ends_on = serializers.DateField(read_only=True, allow_null=True)
    joined_on = serializers.SerializerMethodField(
        help_text="The day the person joined. Null for a request that waits."
    )
    has_signed_in = serializers.SerializerMethodField(
        help_text="False for a member whose account came from an import and is not used yet."
    )

    class Meta:
        model = Membership
        fields = (
            "id",
            "organization",
            "user",
            "role",
            "state",
            "officer_title",
            "term_ends_on",
            "joined_on",
            "has_signed_in",
            "created_at",
        )
        read_only_fields = fields

    @extend_schema_field(serializers.DateField(allow_null=True))
    def get_joined_on(self, obj: Membership) -> str | None:
        """Return the join date on the campus calendar, as the involvement record shows it."""
        if obj.state == Membership.State.PENDING:
            return None
        return timezone.localdate(obj.decision_at or obj.created_at).isoformat()

    def get_has_signed_in(self, obj: Membership) -> bool:
        """Return whether anyone has used the member's account."""
        return obj.user.unclaimed_since is None


class PublicMemberSerializer(serializers.ModelSerializer):
    """Public roster serializer exposing only non-sensitive member fields."""

    user_id = serializers.UUIDField(source="user.id", read_only=True)
    display_name = serializers.SerializerMethodField()
    term_ends_on = serializers.DateField(read_only=True, allow_null=True)

    class Meta:
        model = Membership
        fields = (
            "id",
            "user_id",
            "display_name",
            "role",
            "officer_title",
            "term_ends_on",
            "created_at",
        )
        read_only_fields = fields

    def get_display_name(self, obj: Membership) -> str:
        """Return display name or 'Former member' for erased accounts."""
        if obj.user.deleted_at is not None:
            return "Former member"
        return obj.user.display_name


EVENT_SUMMARY_FIELDS: tuple[str, ...] = (
    "id",
    "organization",
    "title",
    "description",
    "category",
    "status",
    "audience",
    "starts_at",
    "ends_at",
    "timezone",
    "location",
    "capacity",
)


class PublicOrganizationSerializer(serializers.ModelSerializer):
    """The public fields of a listed club, the only organization data an API token receives."""

    logo_url = serializers.CharField(source="resolved_logo_url", read_only=True)
    cover_image_url = serializers.CharField(source="resolved_cover_image_url", read_only=True)

    class Meta:
        model = Organization
        fields = (
            "id",
            "name",
            "slug",
            "tagline",
            "description",
            "category",
            "logo_url",
            "cover_image_url",
        )
        read_only_fields = fields


class PublicEventOrganizationSerializer(serializers.ModelSerializer):
    """The identity of the club that hosts a public event."""

    class Meta:
        model = Organization
        fields = ("id", "name", "slug")
        read_only_fields = fields


class PublicEventSerializer(serializers.ModelSerializer):
    """The public fields of a campus event, the only event data an API token receives.

    ``url`` is the event's page on the site, or an empty string when the public site URL is not
    configured.
    """

    organization = PublicEventOrganizationSerializer(read_only=True)
    url = serializers.SerializerMethodField()

    class Meta:
        model = Event
        fields = (
            "id",
            "organization",
            "title",
            "description",
            "category",
            "starts_at",
            "ends_at",
            "timezone",
            "location",
            "url",
        )
        read_only_fields = fields

    def get_url(self, obj: Event) -> str:
        """Return the event's page on the site.

        Args:
            obj: The event.

        Returns:
            The absolute URL, or an empty string when the public site URL is not configured.
        """
        return event_link(obj)


class EventSummarySerializer(serializers.ModelSerializer):
    """Compact campus event representation nested in registrations and attendances."""

    organization = OrganizationShortSerializer(read_only=True)

    class Meta:
        model = Event
        fields = EVENT_SUMMARY_FIELDS
        read_only_fields = fields


class EventSeriesRefSerializer(serializers.ModelSerializer):
    """The series an event belongs to: its id, the summary of its repeat, and whether it is live.

    A date of a series that is not live publishes together with the series.
    """

    summary = serializers.CharField(read_only=True)
    published = serializers.SerializerMethodField()

    class Meta:
        model = EventSeries
        fields = ("id", "summary", "published")
        read_only_fields = fields

    def get_published(self, obj: EventSeries) -> bool:
        """Say whether the series has been published.

        Args:
            obj: The EventSeries instance.

        Returns:
            True once the series is live.
        """
        return obj.published_at is not None


def _annotation(obj: Event, name: str) -> Any:
    """Read a queryset annotation, raising AttributeError if the queryset did not add it.

    Args:
        obj: The Event instance.
        name: Annotation attribute name.

    Returns:
        The annotated value.
    """
    return getattr(obj, name)


class EventViewerSerializer(serializers.ModelSerializer):
    """Base for event payloads with per-viewer flags read from query annotations.

    Subclasses must be fed querysets annotated by ``with_active_registration_count`` and
    ``with_viewer_state``, so the flags cost no per-row queries.
    """

    organization = OrganizationShortSerializer(read_only=True)
    active_registrations_count = serializers.IntegerField(source="active_reg_count", read_only=True)
    waitlist_count = serializers.IntegerField(read_only=True)
    registration_status = serializers.CharField(
        source="viewer_registration_status", read_only=True, allow_null=True
    )
    is_registered = serializers.SerializerMethodField()
    is_interested = serializers.BooleanField(source="viewer_is_interested", read_only=True)
    can_manage = serializers.SerializerMethodField()
    spots_left = serializers.SerializerMethodField()
    checkin_pin = serializers.SerializerMethodField()
    offer_expires_at = serializers.SerializerMethodField()
    waitlist_position = serializers.SerializerMethodField()
    cover_url = serializers.CharField(read_only=True, allow_null=True)

    def get_offer_expires_at(self, obj: Event) -> datetime | None:
        """Return when the viewer's offered spot lapses, if they hold an open offer.

        Args:
            obj: The Event instance.

        Returns:
            The offer deadline, or None when the viewer has no offer.
        """
        if _annotation(obj, "viewer_registration_status") != Registration.Status.OFFERED:
            return None
        return _annotation(obj, "viewer_offer_expires_at")

    def get_waitlist_position(self, obj: Event) -> int | None:
        """Return the viewer's place on this event's waitlist, if they are waiting.

        Args:
            obj: The Event instance.

        Returns:
            The 1-based position, or None when the viewer is not on the waitlist.
        """
        if _annotation(obj, "viewer_registration_status") != Registration.Status.WAITLISTED:
            return None
        request = self.context.get("request")
        if request is None:
            return None
        return viewer_waitlist_position(obj, request.user)

    def get_checkin_pin(self, obj: Event) -> str:
        """Return the check-in PIN only to users who may manage the event.

        Args:
            obj: The Event instance.

        Returns:
            PIN code string if authorized, otherwise empty string.
        """
        return revealed_checkin_pin(obj) if self.get_can_manage(obj) else ""

    def get_is_registered(self, obj: Event) -> bool:
        """Report whether the requesting user holds an active registration.

        Args:
            obj: The Event instance.

        Returns:
            True if the registration status is active, False otherwise.
        """
        return _annotation(obj, "viewer_registration_status") == Registration.Status.REGISTERED

    def get_can_manage(self, obj: Event) -> bool:
        """Report whether the requesting user may manage the event.

        Args:
            obj: The Event instance.

        Returns:
            True for staff or active officers of the hosting organization.
        """
        request = self.context.get("request")
        if request is None:
            return False
        return bool(request.user.is_staff) or bool(_annotation(obj, "viewer_is_officer"))

    def get_spots_left(self, obj: Event) -> int | None:
        """Return remaining capacity, or None for uncapped events.

        Args:
            obj: The Event instance.

        Returns:
            Non-negative spots left, or None when the event has no capacity limit.
        """
        if obj.capacity is None:
            return None
        held = _annotation(obj, "active_reg_count") + _annotation(obj, "offered_reg_count")
        return max(obj.capacity - held, 0)


class EventQuestionSerializer(serializers.ModelSerializer):
    """An RSVP question as attendees see it. Answers are never part of this."""

    class Meta:
        model = EventQuestion
        fields = ("id", "kind", "label", "help_text", "options", "required", "sort")
        read_only_fields = fields


class EventQuestionWriteSerializer(serializers.Serializer[dict[str, Any]]):
    """Fields an event manager sends for an RSVP question. Partial on PATCH."""

    kind = serializers.ChoiceField(choices=EventQuestion.Kind.choices)
    label = serializers.CharField(max_length=300)  # type: ignore[assignment]
    help_text = serializers.CharField(  # type: ignore[assignment]
        max_length=2000, allow_blank=True, required=False
    )
    options = serializers.ListField(
        child=serializers.CharField(max_length=200, allow_blank=True),
        max_length=20,
        required=False,
    )
    required = serializers.BooleanField(required=False)  # type: ignore[assignment]
    sort = serializers.IntegerField(min_value=0, max_value=1000, required=False)


class EventRsvpRequestSerializer(serializers.Serializer[dict[str, Any]]):
    """Body of an RSVP: answers to the event's questions, keyed by question id."""

    answers = serializers.DictField(child=serializers.JSONField(), required=False)


class EventListSerializer(EventViewerSerializer):
    """Serializer for listing campus events with per-viewer registration flags."""

    series = EventSeriesRefSerializer(read_only=True)
    has_questions = serializers.SerializerMethodField()

    class Meta:
        model = Event
        fields = (
            *EVENT_SUMMARY_FIELDS,
            "active_registrations_count",
            "waitlist_enabled",
            "waitlist_count",
            "registration_status",
            "is_registered",
            "is_interested",
            "can_manage",
            "spots_left",
            "checkin_pin",
            "series",
            "has_questions",
            "cover_url",
            "free_food",
        )
        read_only_fields = fields

    def get_has_questions(self, obj: Event) -> bool:
        """Say whether the RSVP asks questions, so the list can open the event to answer them.

        Args:
            obj: The event. The list annotates ``has_questions``; a single event asks once.

        Returns:
            True when the event has at least one question.
        """
        annotated = getattr(obj, "has_questions", None)
        if annotated is not None:
            return bool(annotated)
        return obj.questions.exists()


class EventReviewSummarySerializer(serializers.ModelSerializer):
    """A reviewer's decision as the officers who run the event see it. The reviewer is not named."""

    class Meta:
        model = EventReview
        fields = ("decision", "comment", "created_at")
        read_only_fields = fields


class EventReviewQueueSerializer(serializers.ModelSerializer):
    """An event waiting for review, as the staff queue shows it, with what the reviewer needs."""

    organization = OrganizationShortSerializer(read_only=True)
    co_hosts = serializers.SerializerMethodField()

    class Meta:
        model = Event
        fields = (
            "id",
            "organization",
            "co_hosts",
            "title",
            "description",
            "category",
            "audience",
            "starts_at",
            "ends_at",
            "timezone",
            "location",
            "capacity",
            "updated_at",
        )
        read_only_fields = fields

    @extend_schema_field(OrganizationShortSerializer(many=True))
    def get_co_hosts(self, obj: Event) -> list[dict[str, Any]]:
        """Return the active clubs that co-host the event, so the reviewer sees its reach.

        Args:
            obj: The Event instance, with ``hosts__organization`` prefetched.

        Returns:
            One short organization payload per active co-host, in the order they were added.
        """
        return [
            OrganizationShortSerializer(host.organization, context=self.context).data
            for host in obj.hosts.all()
            if host.organization.status == Organization.Status.ACTIVE
        ]


class EventCoHostRequestSerializer(serializers.Serializer[dict[str, Any]]):
    """Body that names the club to add to, or remove from, an event's co-hosts."""

    organization = serializers.PrimaryKeyRelatedField(queryset=Organization.objects.all())


class EventReviewRequestSerializer(serializers.Serializer[dict[str, Any]]):
    """Body of a review decision: approve, or request changes with a comment."""

    decision = serializers.ChoiceField(choices=EventReview.Decision.choices)
    comment = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=REVIEW_COMMENT_MAX
    )
    expected_updated_at = serializers.DateTimeField(
        help_text="The event's updated_at as the review queue showed it, so the reviewer "
        "decides only on what they saw."
    )


class EventDetailSerializer(EventViewerSerializer):
    """Detailed serializer for campus event with caller registration state and PIN."""

    series = EventSeriesRefSerializer(read_only=True)
    questions = EventQuestionSerializer(many=True, read_only=True)
    latest_review = serializers.SerializerMethodField()
    co_hosts = serializers.SerializerMethodField()
    is_host_manager = serializers.SerializerMethodField()
    has_online_link = serializers.SerializerMethodField()
    online_url = serializers.SerializerMethodField()
    cover_id = serializers.SerializerMethodField()

    @extend_schema_field(OrganizationShortSerializer(many=True))
    def get_co_hosts(self, obj: Event) -> list[dict[str, Any]]:
        """Return the clubs that co-host the event, in the order they were added.

        A club the viewer cannot see is left out, so an unlisted or archived co-host is named only
        to its own members. The event's managers see every co-host.

        Args:
            obj: The Event instance, with ``hosts`` prefetched.

        Returns:
            One short organization payload per co-host the viewer may see.
        """
        request = self.context.get("request")
        viewer: User | AnonymousUser = request.user if request is not None else AnonymousUser()
        manages = can_manage_event(viewer, obj)
        return [
            OrganizationShortSerializer(host.organization, context=self.context).data
            for host in obj.hosts.all()
            if manages or organization_is_visible_to(viewer, host.organization)
        ]

    def get_is_host_manager(self, obj: Event) -> bool:
        """Say whether the viewer runs the hosting club: only they may cancel or change co-hosts.

        Args:
            obj: The Event instance.

        Returns:
            True for staff and officers of the hosting club.
        """
        request = self.context.get("request")
        if request is None:
            return False
        return can_manage_organization(request.user, obj.organization)

    def get_has_online_link(self, obj: Event) -> bool:
        """Say whether the event has an online join link, without showing the link.

        Args:
            obj: The Event instance.

        Returns:
            True when the event has a join link.
        """
        return bool(obj.online_url)

    def get_online_url(self, obj: Event) -> str | None:
        """Return the join link to the people it is for: registered viewers and managers.

        Args:
            obj: The Event instance, annotated with the viewer's registration status.

        Returns:
            The link, or None for everyone else, including waitlisted and offered people.
        """
        if not obj.online_url:
            return None
        registered = (
            _annotation(obj, "viewer_registration_status") == Registration.Status.REGISTERED
        )
        if registered or self.get_can_manage(obj):
            return obj.online_url
        return None

    def get_cover_id(self, obj: Event) -> uuid.UUID | None:
        """Return the id of the event's cover image to the people who run the event.

        Duplicating an event reuses the cover, so only a manager needs its id.

        Args:
            obj: The Event instance.

        Returns:
            The cover's asset id for a manager, or None for everyone else and for no cover.
        """
        if obj.cover_id is None or not self.get_can_manage(obj):
            return None
        return obj.cover_id

    @extend_schema_field(EventReviewSummarySerializer(allow_null=True))
    def get_latest_review(self, obj: Event) -> dict[str, Any] | None:
        """Return the latest staff decision, for the people who run the event only.

        Args:
            obj: The Event instance.

        Returns:
            The decision, comment and time, or None for other viewers and unreviewed events.
        """
        if not self.get_can_manage(obj):
            return None
        review = obj.reviews.first()
        if review is None:
            return None
        return EventReviewSummarySerializer(review).data

    class Meta:
        model = Event
        fields = (
            "id",
            "organization",
            "title",
            "description",
            "category",
            "status",
            "source",
            "audience",
            "starts_at",
            "ends_at",
            "timezone",
            "location",
            "capacity",
            "waitlist_enabled",
            "waitlist_mode",
            "offer_hours",
            "waitlist_count",
            "waitlist_position",
            "offer_expires_at",
            "checkin_pin",
            "created_at",
            "registration_status",
            "is_registered",
            "is_interested",
            "can_manage",
            "spots_left",
            "active_registrations_count",
            "series",
            "questions",
            "latest_review",
            "co_hosts",
            "is_host_manager",
            "cover_url",
            "free_food",
            "accessibility_notes",
            "has_online_link",
            "online_url",
            "cover_id",
            "series_detached",
        )
        read_only_fields = fields


class EventWriteSerializer(serializers.ModelSerializer):
    """Serializer for creating and modifying event records."""

    organization = serializers.PrimaryKeyRelatedField(queryset=Organization.objects.all())
    # An event cover uploaded for the hosting club; null removes the current cover.
    cover_id = serializers.UUIDField(required=False, allow_null=True, write_only=True)
    # A CharField, not a URLField, so a link that is not https gets the service's own message.
    online_url = serializers.CharField(max_length=500, required=False, allow_blank=True)

    class Meta:
        model = Event
        fields = (
            "organization",
            "title",
            "description",
            "category",
            "status",
            "audience",
            "starts_at",
            "ends_at",
            "timezone",
            "location",
            "online_url",
            "accessibility_notes",
            "free_food",
            "capacity",
            "waitlist_enabled",
            "waitlist_mode",
            "offer_hours",
            "cover_id",
        )
        read_only_fields = ("status",)


class EventCreateSerializer(EventWriteSerializer):
    """Create body: the event fields, plus RSVP questions saved in the same transaction."""

    questions = EventQuestionWriteSerializer(many=True, required=False)

    class Meta:
        model = Event
        fields = (
            "organization",
            "title",
            "description",
            "category",
            "status",
            "audience",
            "starts_at",
            "ends_at",
            "timezone",
            "location",
            "online_url",
            "accessibility_notes",
            "free_food",
            "capacity",
            "waitlist_enabled",
            "waitlist_mode",
            "offer_hours",
            "cover_id",
            "questions",
        )
        read_only_fields = ("status",)


# Fields each edit scope may change. Anything else in a series PATCH is refused, not ignored.
SERIES_OCCURRENCE_FIELDS = (
    "title",
    "description",
    "category",
    "audience",
    "starts_at",
    "ends_at",
    "timezone",
    "location",
    "online_url",
    "accessibility_notes",
    "free_food",
    "capacity",
    "waitlist_enabled",
    "waitlist_mode",
    "offer_hours",
)
SERIES_SCHEDULE_FIELDS = ("rrule", "starts_at", "ends_at", "timezone")
SERIES_TEMPLATE_API_FIELDS = (
    "title",
    "description",
    "category",
    "audience",
    "location",
    "online_url",
    "accessibility_notes",
    "free_food",
    "capacity",
    "waitlist_enabled",
    "waitlist_mode",
    "offer_hours",
    "cover_id",
)


class EventSeriesDetailSerializer(serializers.ModelSerializer):
    """A repeating event as its managers see it: the rule, the shared details and the summary."""

    organization = OrganizationShortSerializer(read_only=True)
    starts_at = serializers.DateTimeField(source="dtstart_local", read_only=True)
    duration_minutes = serializers.SerializerMethodField()
    summary = serializers.CharField(read_only=True)
    is_published = serializers.SerializerMethodField()

    class Meta:
        model = EventSeries
        fields = (
            "id",
            "organization",
            "title",
            "description",
            "category",
            "audience",
            "location",
            "capacity",
            "waitlist_enabled",
            "waitlist_mode",
            "offer_hours",
            "rrule",
            "timezone",
            "starts_at",
            "duration_minutes",
            "status",
            "is_published",
            "summary",
            "created_at",
        )
        read_only_fields = fields

    def get_duration_minutes(self, obj: EventSeries) -> int:
        """Return the length of one date in whole minutes.

        Args:
            obj: The series.

        Returns:
            Minutes between the start and end of one date.
        """
        return int(obj.duration.total_seconds() // 60)

    def get_is_published(self, obj: EventSeries) -> bool:
        """Report whether the series has been published, or sent for review when approval is on.

        Args:
            obj: The series.

        Returns:
            True once the series has been published. Its later dates wait for review if
            ``review_new_dates`` is set.
        """
        return obj.published_at is not None


def _check_rrule(value: str) -> str:
    """Check that a repeat rule is inside the supported subset.

    Args:
        value: Rule text from the request.

    Returns:
        The rule, unchanged, when it is valid.

    Raises:
        serializers.ValidationError: If the rule is outside the subset.
    """
    try:
        parse_rule(value)
    except RecurrenceError as exc:
        raise serializers.ValidationError(str(exc)) from exc
    return value


class EventSeriesWriteSerializer(serializers.Serializer[dict[str, Any]]):
    """Create request for a repeating event: first date, repeat rule and shared details."""

    organization = serializers.PrimaryKeyRelatedField(queryset=Organization.objects.all())
    rrule = serializers.CharField(max_length=255)
    title = serializers.CharField(max_length=255)
    description = serializers.CharField(required=False, allow_blank=True, default="")
    category = serializers.ChoiceField(
        choices=Event.Category.choices, required=False, default=Event.Category.WORKSHOP
    )
    audience = serializers.ChoiceField(
        choices=Event.Audience.choices, required=False, allow_null=True, default=None
    )
    starts_at = serializers.DateTimeField()
    ends_at = serializers.DateTimeField()
    timezone = serializers.CharField(max_length=64, required=False, default="UTC")
    location = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    capacity = serializers.IntegerField(min_value=0, required=False, allow_null=True, default=None)
    waitlist_enabled = serializers.BooleanField(required=False, default=False)
    waitlist_mode = serializers.ChoiceField(
        choices=Event.WaitlistMode.choices, required=False, default=Event.WaitlistMode.AUTO
    )
    offer_hours = serializers.IntegerField(min_value=1, max_value=168, required=False, default=24)
    cover_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    online_url = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    accessibility_notes = serializers.CharField(
        max_length=1000, required=False, allow_blank=True, default=""
    )
    free_food = serializers.BooleanField(required=False, default=False)

    def validate_rrule(self, value: str) -> str:
        """Check the repeat rule is in the supported subset.

        Args:
            value: Rule text from the request.

        Returns:
            The rule, unchanged, when it is valid.
        """
        return _check_rrule(value)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Check the first date ends after it starts.

        Args:
            attrs: Validated field values.

        Returns:
            The attributes, unchanged.

        Raises:
            serializers.ValidationError: If the end is not after the start.
        """
        if attrs["ends_at"] <= attrs["starts_at"]:
            raise serializers.ValidationError({"ends_at": "The event must end after it starts."})
        return attrs


class EventSeriesOccurrenceSerializer(serializers.ModelSerializer):
    """Fields one date can change on its own, under the "this event" scope."""

    online_url = serializers.CharField(max_length=500, required=False, allow_blank=True)

    class Meta:
        model = Event
        fields = SERIES_OCCURRENCE_FIELDS


class EventSeriesScheduleSerializer(serializers.Serializer[dict[str, Any]]):
    """Schedule and repeat changes, under the "this and following" scope."""

    rrule = serializers.CharField(max_length=255, required=False)
    starts_at = serializers.DateTimeField(required=False)
    ends_at = serializers.DateTimeField(required=False)
    timezone = serializers.CharField(max_length=64, required=False)

    def validate_rrule(self, value: str) -> str:
        """Check the repeat rule is in the supported subset.

        Args:
            value: Rule text from the request.

        Returns:
            The rule, unchanged, when it is valid.
        """
        return _check_rrule(value)


class EventSeriesTemplateSerializer(serializers.ModelSerializer):
    """Shared details, under the "all events" scope."""

    cover_id = serializers.UUIDField(required=False, allow_null=True, write_only=True)
    online_url = serializers.CharField(max_length=500, required=False, allow_blank=True)

    class Meta:
        model = EventSeries
        fields = SERIES_TEMPLATE_API_FIELDS


class RegistrationSerializer(serializers.ModelSerializer):
    """Serializer for event attendee registrations, including waitlist place and offer deadline."""

    event = EventSummarySerializer(read_only=True)
    user = UserMeSerializer(read_only=True)
    waitlist_position = serializers.SerializerMethodField()

    class Meta:
        model = Registration
        fields = (
            "id",
            "event",
            "user",
            "status",
            "registered_at",
            "waitlisted_at",
            "waitlist_position",
            "offer_expires_at",
        )
        read_only_fields = fields

    def get_waitlist_position(self, obj: Registration) -> int | None:
        """Return the 1-based waitlist place of a waiting registration.

        Uses the ``queue_position`` the roster query numbers in SQL when it is present.

        Args:
            obj: The Registration instance.

        Returns:
            The position, or None when the registration is not on the waitlist.
        """
        queued = getattr(obj, "queue_position", None)
        if queued is not None:
            return int(queued)
        return waitlist_position(obj)


class RegistrationAnswerSerializer(serializers.ModelSerializer):
    """One attendee answer with the question it answers. Shown on the manager roster only."""

    question = serializers.UUIDField(source="question_id", read_only=True)
    label = serializers.CharField(source="question.label", read_only=True)  # type: ignore[assignment]
    kind = serializers.CharField(source="question.kind", read_only=True)

    class Meta:
        model = RegistrationAnswer
        fields = ("question", "label", "kind", "value")
        read_only_fields = fields


class RosterRegistrationSerializer(RegistrationSerializer):
    """Roster row for event managers: the registration and the answers it gave.

    Answers stay off RegistrationSerializer, which attendees also receive for their own RSVP.
    """

    answers = RegistrationAnswerSerializer(many=True, read_only=True)

    class Meta:
        model = Registration
        fields = (
            "id",
            "event",
            "user",
            "status",
            "registered_at",
            "waitlisted_at",
            "waitlist_position",
            "offer_expires_at",
            "answers",
        )
        read_only_fields = fields


class AttendanceSerializer(serializers.ModelSerializer):
    """Serializer for event check-in and attendance records."""

    registration = RegistrationSerializer(read_only=True)
    checked_in_by = UserMeSerializer(read_only=True)
    is_voided = serializers.BooleanField(read_only=True)

    class Meta:
        model = Attendance
        fields = (
            "id",
            "registration",
            "checked_in_at",
            "checked_in_by",
            "is_voided",
            "source",
            "created_at",
        )
        read_only_fields = fields


class CheckInDisplaySerializer(serializers.Serializer):
    """Room code, PIN and countdown an officer presents for an event."""

    code = serializers.CharField(read_only=True)
    pin = serializers.CharField(read_only=True)
    seconds_remaining = serializers.IntegerField(read_only=True)


class AttendeePassSerializer(serializers.Serializer):
    """Signed pass token an attendee shows at the door, with its expiry."""

    token = serializers.CharField(read_only=True)
    expires_at = serializers.DateTimeField(read_only=True)


class InterestStateSerializer(serializers.Serializer):
    """Whether the signed-in student marked an event interested, after a save or clear request."""

    is_interested = serializers.BooleanField()


class FollowStateSerializer(serializers.Serializer):
    """Whether the signed-in student follows a club, after a follow or unfollow request."""

    is_following = serializers.BooleanField()


class CalendarTokenResponseSerializer(serializers.Serializer):
    """State of the user's calendar feed link.

    ``token`` and ``feed_path`` are null when the link is inactive, or when it is active but its
    URL cannot be shown again (created before this was possible, or without ENGAGE_SECRETS_KEY).
    """

    active = serializers.BooleanField()
    token = serializers.CharField(allow_null=True)
    feed_path = serializers.CharField(allow_null=True)


class MyInvolvementSerializer(serializers.Serializer):
    """Response payload for current user involvements."""

    memberships = MembershipSerializer(many=True)
    registrations = RegistrationSerializer(many=True)
    attendances = AttendanceSerializer(many=True)


class InvolvementClubSerializer(serializers.Serializer):
    """One club row on an involvement record."""

    organization_name = serializers.CharField()
    organization_slug = serializers.CharField()
    role = serializers.CharField()
    position_title = serializers.CharField()
    status = serializers.CharField()
    joined_on = serializers.DateField()


class InvolvementEventSerializer(serializers.Serializer):
    """One checked-in club event on an involvement record."""

    title = serializers.CharField()
    club_name = serializers.CharField()
    club_slug = serializers.CharField()
    starts_on = serializers.DateField()


class InvolvementOfficerRoleSerializer(serializers.Serializer):
    """One past officer seat on an involvement record, kept when the seat ended."""

    organization_name = serializers.CharField()
    organization_slug = serializers.CharField()
    position_title = serializers.CharField()
    started_on = serializers.DateField()
    ended_on = serializers.DateField()


class InvolvementTermSerializer(serializers.Serializer):
    """One term group on an involvement record. ``id`` and the dates are null for "Other"."""

    id = serializers.UUIDField(allow_null=True)
    name = serializers.CharField()
    starts_on = serializers.DateField(allow_null=True)
    ends_on = serializers.DateField(allow_null=True)
    clubs = InvolvementClubSerializer(many=True)
    events = InvolvementEventSerializer(many=True)
    officer_roles = InvolvementOfficerRoleSerializer(many=True)


class InvolvementBadgeSerializer(serializers.Serializer):
    """One earned badge on an involvement record. ``image_url`` is null when there is no image."""

    id = serializers.UUIDField()
    name = serializers.CharField()
    description = serializers.CharField()
    image_url = serializers.CharField(allow_null=True)
    issuer_name = serializers.CharField()
    awarded_on = serializers.DateField()


class InvolvementImportSerializer(serializers.Serializer):
    """Clubs and events imported from another system. Engage verified none of them."""

    source_label = serializers.CharField(
        help_text="Name of the system they came from. Empty when it is not known."
    )
    clubs = InvolvementClubSerializer(many=True)
    events = InvolvementEventSerializer(many=True)


class InvolvementRecordSerializer(serializers.Serializer):
    """A student's involvement record: badges, then the clubs and events grouped by term."""

    display_name = serializers.CharField()
    campus_name = serializers.SerializerMethodField()
    badges = InvolvementBadgeSerializer(many=True)
    terms = InvolvementTermSerializer(many=True)
    imported = InvolvementImportSerializer(many=True)

    @extend_schema_field(str)
    def get_campus_name(self, obj: Any) -> str:
        """Return the institution name that the record is issued under.

        Args:
            obj: The record being serialized. Unused: the name comes from settings.

        Returns:
            The brand name, which is the campus name.
        """
        return str(settings.ENGAGE_BRAND_NAME)


class PublicInvolvementClubSerializer(serializers.Serializer):
    """One club row on a shared record. The club's address (its slug) is left out."""

    organization_name = serializers.CharField()
    role = serializers.CharField()
    position_title = serializers.CharField()
    status = serializers.CharField()
    joined_on = serializers.DateField()


class PublicInvolvementEventSerializer(serializers.Serializer):
    """One checked-in club event on a shared record. The club's address (its slug) is left out."""

    title = serializers.CharField()
    club_name = serializers.CharField()
    starts_on = serializers.DateField()


class PublicInvolvementOfficerRoleSerializer(serializers.Serializer):
    """One past officer seat on a shared record. The club's address (its slug) is left out."""

    organization_name = serializers.CharField()
    position_title = serializers.CharField()
    started_on = serializers.DateField()
    ended_on = serializers.DateField()


class PublicInvolvementTermSerializer(serializers.Serializer):
    """One term group on a shared record. ``id`` and the dates are null for "Other"."""

    id = serializers.UUIDField(allow_null=True)
    name = serializers.CharField()
    starts_on = serializers.DateField(allow_null=True)
    ends_on = serializers.DateField(allow_null=True)
    clubs = PublicInvolvementClubSerializer(many=True)
    events = PublicInvolvementEventSerializer(many=True)
    officer_roles = PublicInvolvementOfficerRoleSerializer(many=True)


class PublicInvolvementImportSerializer(InvolvementImportSerializer):
    """Imported clubs and events on a shared record. The clubs' slugs are left out."""

    clubs = PublicInvolvementClubSerializer(many=True)  # type: ignore[assignment]
    events = PublicInvolvementEventSerializer(many=True)  # type: ignore[assignment]


class PublicInvolvementRecordSerializer(InvolvementRecordSerializer):
    """A shared record, with the day its link stops working. It names clubs but not their slugs."""

    terms = PublicInvolvementTermSerializer(many=True)  # type: ignore[assignment]
    imported = PublicInvolvementImportSerializer(many=True)
    expires_on = serializers.DateField()


class MyBadgeSerializer(serializers.Serializer):
    """One badge the signed-in student has earned and that has not been revoked."""

    id = serializers.UUIDField(source="pk", read_only=True)
    name = serializers.CharField(source="badge.name", read_only=True)
    description = serializers.CharField(source="badge.description", read_only=True)
    image_url = serializers.CharField(source="badge.image.url", read_only=True, allow_null=True)
    issuer_name = serializers.SerializerMethodField()
    awarded_at = serializers.DateTimeField(read_only=True)

    @extend_schema_field(str)
    def get_issuer_name(self, obj: BadgeAward) -> str:
        """Return the club that issued the badge, or the campus name for a campus-wide badge.

        Args:
            obj: The award being serialized.

        Returns:
            The issuing club's name, or the brand name.
        """
        issuer = obj.badge.issuer
        return issuer.name if issuer is not None else str(settings.ENGAGE_BRAND_NAME)


class RecordShareSerializer(serializers.Serializer):
    """A live record link, without its token. The token is never listed again."""

    id = serializers.UUIDField(read_only=True)
    created_on = serializers.DateField(read_only=True)
    expires_on = serializers.DateField(read_only=True)
    include_unlisted = serializers.BooleanField(
        read_only=True, help_text="Whether the link shows unlisted clubs and members-only events."
    )


class RecordShareCreatedSerializer(RecordShareSerializer):
    """A new record link. ``path`` carries the token, and it is returned only by the create call."""

    path = serializers.CharField(read_only=True)


class RecordShareCreateSerializer(serializers.Serializer):
    """Request body for a new record link."""

    expires_in_days = serializers.ChoiceField(choices=list(RECORD_SHARE_EXPIRY_DAYS))
    include_unlisted = serializers.BooleanField(
        default=False, help_text="Whether the link shows unlisted clubs and members-only events."
    )


class RecommendationSerializer(serializers.Serializer):
    """Serializer for recommended organizations with peer count bucket and reason."""

    organization = OrganizationShortSerializer(read_only=True)
    peer_bucket = serializers.CharField(read_only=True)
    reason = serializers.CharField(read_only=True)


class UserPreferencesSerializer(serializers.Serializer):
    """Serializer for user privacy and signal-sharing preferences."""

    share_course_signals = serializers.BooleanField()


class NotificationSerializer(serializers.ModelSerializer):
    """Read-only in-app notification row for the inbox."""

    class Meta:
        """Expose the inbox fields. Email addresses and delivery state are not included."""

        model = Notification
        fields = ("id", "kind", "title", "body", "url", "read_at", "created_at")
        read_only_fields = fields


class NotificationPreferenceSerializer(serializers.Serializer):
    """One kind's channel settings as shown in the preferences table."""

    kind = serializers.ChoiceField(choices=NotificationKind.choices, read_only=True)
    title = serializers.CharField(read_only=True)
    transactional = serializers.BooleanField(read_only=True)
    email = serializers.BooleanField(read_only=True)
    in_app = serializers.BooleanField(read_only=True)
    push = serializers.BooleanField(read_only=True)


class NotificationPreferencesResponseSerializer(serializers.Serializer):
    """Full preference table returned by GET and PATCH."""

    preferences = NotificationPreferenceSerializer(many=True)


class NotificationPreferenceChangeSerializer(serializers.Serializer):
    """One requested channel change. At least one of email, in_app or push must be given."""

    kind = serializers.ChoiceField(choices=NotificationKind.choices)
    email = serializers.BooleanField(required=False)
    in_app = serializers.BooleanField(required=False)
    push = serializers.BooleanField(required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Require a channel to change and refuse to turn off a transactional email.

        Args:
            attrs: Validated field values.

        Returns:
            The validated attributes.

        Raises:
            serializers.ValidationError: If neither channel is given, or email is turned off for
                a transactional kind.
        """
        if not {"email", "in_app", "push"} & attrs.keys():
            raise serializers.ValidationError("Give email, in_app or push to change.")
        if attrs.get("email") is False and attrs["kind"] in TRANSACTIONAL_KINDS:
            raise serializers.ValidationError(
                {"email": "This email is required and cannot be turned off."}
            )
        return attrs


class NotificationPreferenceUpdateSerializer(serializers.Serializer):
    """Body of a preferences PATCH: a list of channel changes."""

    preferences = NotificationPreferenceChangeSerializer(many=True, allow_empty=False)


class PushConfigSerializer(serializers.Serializer):
    """Whether web push is set up, and the public key a browser needs to subscribe."""

    enabled = serializers.BooleanField(read_only=True)
    public_key = serializers.CharField(read_only=True, allow_null=True)


class PushKeysSerializer(serializers.Serializer):
    """The ``keys`` object of a browser push subscription."""

    p256dh = serializers.CharField(max_length=255)
    auth = serializers.CharField(max_length=64)


class PushSubscriptionSerializer(serializers.Serializer):
    """Body of a subscribe call: the endpoint and keys a browser reports for this device."""

    endpoint = serializers.CharField(max_length=2048)
    keys = PushKeysSerializer()

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Accept only a known push service and well-formed keys.

        Args:
            attrs: Validated field values.

        Returns:
            The validated attributes.

        Raises:
            serializers.ValidationError: If the endpoint or a key is not acceptable.
        """
        try:
            validate_push_endpoint(attrs["endpoint"])
            validate_subscription_keys(attrs["keys"]["p256dh"], attrs["keys"]["auth"])
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc
        return attrs


class PushUnsubscribeSerializer(serializers.Serializer):
    """Body of an unsubscribe call: the endpoint of the device to remove."""

    endpoint = serializers.CharField(max_length=2048)


class PushCheckSerializer(serializers.Serializer):
    """Body of a check call: the push endpoint this browser reports for itself."""

    endpoint = serializers.CharField(max_length=2048)


class PushStatusSerializer(serializers.Serializer):
    """Whether a push endpoint is one of the signed-in learner's own devices."""

    subscribed = serializers.BooleanField(read_only=True)


class NotificationReadSerializer(serializers.Serializer):
    """Body of a mark-as-read POST: either ``ids`` or ``all``, never both."""

    ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, allow_empty=False, max_length=500
    )
    all = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Require exactly one of ``ids`` or ``all``.

        Args:
            attrs: Validated field values.

        Returns:
            The validated attributes.

        Raises:
            serializers.ValidationError: If both or neither are given.
        """
        has_ids = "ids" in attrs
        if has_ids == bool(attrs.get("all")):
            raise serializers.ValidationError("Give either ids or all: true.")
        return attrs


class CourseAttendanceSummarySerializer(serializers.Serializer):
    """Serializer for course event attendance summary metrics."""

    event_id = serializers.UUIDField(source="id")
    title = serializers.CharField()
    starts_at = serializers.DateTimeField()
    ends_at = serializers.DateTimeField()
    registered_count = serializers.IntegerField()
    attended_count = serializers.IntegerField()


class DeepLinkContextSerializer(serializers.Serializer):
    """Context summary inside a deep link session."""

    id = serializers.UUIDField()
    title = serializers.CharField(allow_blank=True)
    label = serializers.CharField(allow_blank=True)  # type: ignore[assignment]


class DeepLinkSessionSerializer(serializers.Serializer):
    """Serializer for deep linking session metadata."""

    id = serializers.UUIDField()
    context = DeepLinkContextSerializer(allow_null=True)  # type: ignore[assignment]
    accept_multiple = serializers.BooleanField()
    can_create_lineitem = serializers.BooleanField()
    expires_at = serializers.DateTimeField()


class DeepLinkCandidateSerializer(serializers.Serializer):
    """Candidate organization or event item available for deep link selection."""

    id = serializers.UUIDField()
    type = serializers.CharField()
    title = serializers.CharField()
    text = serializers.CharField(allow_blank=True)
    category = serializers.CharField(allow_blank=True, required=False)
    kind = serializers.CharField(required=False)
    slug = serializers.CharField(allow_blank=True, required=False)
    organization_name = serializers.CharField(allow_blank=True, required=False)


class DeepLinkItemInputSerializer(serializers.Serializer):
    """Single item selected in a deep link response request."""

    type = serializers.ChoiceField(choices=["org", "event"])
    id = serializers.UUIDField()


class DeepLinkRespondRequestSerializer(serializers.Serializer):
    """Request payload containing items chosen in deep link picker."""

    items = serializers.ListField(child=DeepLinkItemInputSerializer(), max_length=50)
    create_line_item = serializers.BooleanField(required=False, default=False)


class DeepLinkRespondResponseSerializer(serializers.Serializer):
    """Response payload containing return parameters and signed JWT."""

    form_action = serializers.CharField()
    jwt = serializers.CharField()


class CourseDataGroupSerializer(serializers.Serializer):
    """A course group the viewer belongs to, as Engage mirrors it."""

    kind = serializers.CharField()
    name = serializers.CharField(allow_blank=True)


class CourseDataCourseSerializer(serializers.Serializer):
    """A course the viewer is enrolled in, as Engage mirrors it. No LMS identifiers."""

    course_id = serializers.UUIDField()
    title = serializers.CharField(allow_blank=True)
    role = serializers.CharField()
    is_active = serializers.BooleanField()
    synced_at = serializers.DateTimeField(allow_null=True)
    groups = CourseDataGroupSerializer(many=True)


class ThemeSerializer(serializers.Serializer[dict[str, object]]):
    """Resolved institution theme (GET /api/v1/theme/)."""

    preset = serializers.ChoiceField(choices=PRESETS, read_only=True)
    primary = serializers.CharField(read_only=True, allow_null=True)
    logoUrl = serializers.CharField(read_only=True, allow_null=True)  # noqa: N815
    name = serializers.CharField(read_only=True)
    campus_timezone = serializers.CharField(read_only=True, allow_null=True)


class AuditEventSerializer(serializers.ModelSerializer):
    """Read-only serializer for organization audit log entries (omits ip_hash and emails)."""

    actor_name = serializers.SerializerMethodField()

    class Meta:
        model = AuditEvent
        fields = (
            "id",
            "at",
            "actor_name",
            "actor_kind",
            "action",
            "object_type",
            "object_id",
            "changes",
            "request_id",
        )
        read_only_fields = fields

    def _tombstoned_user_ids(self) -> set[str]:
        """Return string UUIDs of tombstoned users referenced by serialized audit events."""
        precomputed = self.context.get("tombstoned_user_ids")
        if precomputed is not None:
            return {str(uid) for uid in precomputed}
        cached = getattr(self, "_cached_tombstoned_user_ids", None)
        if cached is not None:
            return cached
        items = (
            list(self.instance)
            if isinstance(self.instance, list | tuple)
            else ([self.instance] if self.instance is not None else [])
        )
        candidate_uuids: list[uuid.UUID] = []
        for item in items:
            if not isinstance(item, AuditEvent) or not isinstance(item.changes, dict):
                continue
            raw_uid = item.changes.get("user_id")
            if raw_uid is None:
                continue
            try:
                candidate_uuids.append(uuid.UUID(str(raw_uid)))
            except (ValueError, TypeError, AttributeError):
                continue
        if candidate_uuids:
            resolved = {
                str(pk)
                for pk in User.objects.filter(
                    pk__in=candidate_uuids, deleted_at__isnull=False
                ).values_list("pk", flat=True)
            }
        else:
            resolved = set()
        self._cached_tombstoned_user_ids = resolved
        return resolved

    def to_representation(self, instance: AuditEvent) -> dict[str, Any]:
        """Serialize the audit event while masking tombstoned user names inside ``changes``."""
        data = dict(super().to_representation(instance))
        raw_changes = data.get("changes")
        if isinstance(raw_changes, dict) and "display_name" in raw_changes:
            uid = raw_changes.get("user_id")
            if uid is not None and str(uid) in self._tombstoned_user_ids():
                masked_changes = dict(raw_changes)
                masked_changes["display_name"] = "Former member"
                data["changes"] = masked_changes
        return data

    def get_actor_name(self, obj: AuditEvent) -> str:
        """Return display label for the actor without exposing email or hashes."""
        if obj.actor is not None:
            if obj.actor.deleted_at is not None:
                return "Former member"
            return obj.actor.display_name or "Member"
        if obj.actor_kind == AuditEvent.ActorKind.LMS_SYNC:
            return "LMS sync"
        if obj.actor_kind == AuditEvent.ActorKind.PLATFORM_PUSH:
            return "Platform connect"
        return "System"


class UserAccountDeleteRequestSerializer(serializers.Serializer[dict[str, Any]]):
    """Confirmation payload required for self-service account erasure."""

    confirmation = serializers.CharField()

    def validate_confirmation(self, value: str) -> str:
        """Require exact confirmation string ``DELETE``."""
        if value != "DELETE":
            raise serializers.ValidationError("Type DELETE to confirm account deletion.")
        return value


class UserAccountDeleteResponseSerializer(serializers.Serializer[dict[str, Any]]):
    """Response payload returned after self-service account erasure."""

    status = serializers.CharField()


class AnnouncementSerializer(serializers.ModelSerializer):
    """Read shape of an announcement, with what the caller may do to it.

    The view passes ``manages`` in the context, so the permission flags cost no extra queries.
    """

    author_name = serializers.SerializerMethodField()
    can_edit = serializers.SerializerMethodField()
    can_remove = serializers.SerializerMethodField()
    hidden_pending_review = serializers.SerializerMethodField()

    class Meta:
        model = Announcement
        fields = (
            "id",
            "title",
            "body",
            "audience",
            "published_at",
            "edited_at",
            "author_name",
            "can_edit",
            "can_remove",
            "hidden_pending_review",
        )

    def get_author_name(self, obj: Announcement) -> str | None:
        """Return the author's display name, or None once the author account was erased.

        Args:
            obj: The announcement.

        Returns:
            The display name, or None.
        """
        return obj.author.display_name if obj.author is not None else None

    def get_hidden_pending_review(self, obj: Announcement) -> bool:
        """Report whether open reports have hidden this update from members.

        Only managers receive hidden updates, so only they see this flag set.

        Args:
            obj: The announcement.

        Returns:
            True while the update is hidden pending staff review.
        """
        return obj.hidden_pending_review_at is not None

    def get_can_edit(self, obj: Announcement) -> bool:
        """Report whether the caller may edit this announcement.

        Args:
            obj: The announcement.

        Returns:
            True for the author, within the edit window, while still managing the club.
        """
        return announcement_can_edit(
            self.context["request"].user, obj, manages=self.context.get("manages")
        )

    def get_can_remove(self, obj: Announcement) -> bool:
        """Report whether the caller may remove this announcement.

        Args:
            obj: The announcement.

        Returns:
            True when the announcement is live and the caller may remove it.
        """
        return announcement_can_remove(
            self.context["request"].user, obj, manages=self.context.get("manages")
        )


class AnnouncementWriteSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for posting an announcement."""

    title = serializers.CharField(max_length=ANNOUNCEMENT_TITLE_MAX_LENGTH)
    body = serializers.CharField(max_length=ANNOUNCEMENT_BODY_MAX_LENGTH)
    audience = serializers.ChoiceField(
        choices=Announcement.Audience.choices,
        default=Announcement.Audience.ALL_MEMBERS,
    )


class AnnouncementEditSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for editing an announcement. The audience cannot change after posting."""

    title = serializers.CharField(max_length=ANNOUNCEMENT_TITLE_MAX_LENGTH, required=False)
    body = serializers.CharField(max_length=ANNOUNCEMENT_BODY_MAX_LENGTH, required=False)


class TermSerializer(serializers.ModelSerializer):
    """Read shape of an academic term, with whether today falls inside its dates."""

    is_current = serializers.SerializerMethodField()

    class Meta:
        model = Term
        fields = ("id", "name", "starts_on", "ends_on", "is_current")
        read_only_fields = fields

    def get_is_current(self, obj: Term) -> bool:
        """Report whether the campus-local date today falls inside the term.

        Args:
            obj: The term.

        Returns:
            True when today is on or between the term's first and last days.
        """
        today = timezone.localdate()
        return obj.starts_on <= today <= obj.ends_on


class OfficerAppointSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for making a member an officer. A position and a free-text title do not combine."""

    officer_title = serializers.CharField(
        max_length=OFFICER_POSITION_TITLE_MAX_LENGTH, required=False, allow_blank=True, default=""
    )
    position = serializers.PrimaryKeyRelatedField(
        queryset=OfficerPosition.objects.all(), required=False, allow_null=True, default=None
    )
    term = serializers.PrimaryKeyRelatedField(
        queryset=Term.objects.all(), required=False, allow_null=True, default=None
    )
    ends_on = serializers.DateField(required=False, allow_null=True, default=None)


class OfficerPositionHolderSerializer(serializers.ModelSerializer):
    """An officer seated in a position, for the club's managers only."""

    membership_id = serializers.UUIDField(source="id", read_only=True)
    display_name = serializers.SerializerMethodField()
    ends_on = serializers.DateField(
        source="term_ends_on",
        read_only=True,
        allow_null=True,
        help_text="Last day of the seat: its own end date, else the term's last day.",
    )

    class Meta:
        model = Membership
        fields = ("membership_id", "display_name", "term_id", "ends_on")
        read_only_fields = fields

    def get_display_name(self, obj: Membership) -> str:
        """Return the holder's name, or their email address when the account has no name.

        Managers already see member email addresses in the roster.

        Args:
            obj: The officer's membership, with its user loaded.

        Returns:
            The name to show: "Former member" for an erased account, and an empty string for an
            account with neither a name nor an email address.
        """
        if obj.user.deleted_at is not None:
            return "Former member"
        return obj.user.display_name or obj.user.email or ""


class OfficerPositionSerializer(serializers.ModelSerializer):
    """Read shape of an officer position, with its handover notes and the officers who hold it.

    For the club's managers only. The position comes from ``list_officer_positions``.
    """

    held_by_me = serializers.SerializerMethodField()
    can_appoint = serializers.BooleanField(
        read_only=True,
        help_text="Whether the viewer may appoint to this position and end the seats in it.",
    )
    holders = OfficerPositionHolderSerializer(many=True, read_only=True)

    class Meta:
        model = OfficerPosition
        fields = (
            "id",
            "title",
            "sort",
            "is_primary_contact",
            "handover_notes",
            "held_by_me",
            "can_appoint",
            "holders",
        )
        read_only_fields = fields

    def get_held_by_me(self, obj: OfficerPosition) -> bool:
        """Report whether the requesting user currently holds this position.

        Args:
            obj: The position, annotated by the list query with ``held_by_me``.

        Returns:
            True when the viewer holds the seat as an active officer.
        """
        return bool(getattr(obj, "held_by_me", False))


class OfficerPositionWriteSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for adding an officer position."""

    title = serializers.CharField(max_length=OFFICER_POSITION_TITLE_MAX_LENGTH)
    sort = serializers.IntegerField(min_value=0, required=False, default=0)
    is_primary_contact = serializers.BooleanField(required=False, default=False)
    handover_notes = serializers.CharField(
        max_length=HANDOVER_NOTES_MAX_LENGTH, required=False, allow_blank=True, default=""
    )


class OfficerPositionEditSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for changing an officer position. Every field is optional."""

    title = serializers.CharField(max_length=OFFICER_POSITION_TITLE_MAX_LENGTH, required=False)
    sort = serializers.IntegerField(min_value=0, required=False)
    is_primary_contact = serializers.BooleanField(required=False)
    handover_notes = serializers.CharField(
        max_length=HANDOVER_NOTES_MAX_LENGTH, required=False, allow_blank=True
    )


class ClubApplicationFounderSerializer(serializers.ModelSerializer):
    """A founder of a club application: their display name and whether they have confirmed.

    Email addresses are never shown here, so a founder list cannot be used to look people up.
    """

    display_name = serializers.CharField(source="user.display_name", read_only=True)
    is_me = serializers.SerializerMethodField()

    class Meta:
        model = ApplicationFounder
        fields = ("id", "display_name", "confirmed_at", "is_me")
        read_only_fields = fields

    def get_is_me(self, obj: ApplicationFounder) -> bool:
        """Report whether this founder row is the requesting user's own.

        Args:
            obj: The founder row.

        Returns:
            True when the row belongs to the requesting user.
        """
        request = self.context.get("request")
        return request is not None and request.user.pk == obj.user_id


class _ClubApplicationViewer:
    """Works out what the requesting user may do with one application, from its loaded founders."""

    def __init__(self, application: OrganizationApplication, user: Any) -> None:
        """Remember the application and the requesting user.

        Args:
            application: The application, with its founders prefetched.
            user: The requesting user, or an anonymous user.
        """
        self.application = application
        self.user = user
        self.is_authenticated = bool(getattr(user, "is_authenticated", False))
        self.is_submitter = self.is_authenticated and application.submitted_by_id == user.pk
        self.founder_row = (
            next((f for f in application.founders.all() if f.user_id == user.pk), None)
            if self.is_authenticated
            else None
        )
        self.editable = application.status in {
            OrganizationApplication.Status.DRAFT,
            OrganizationApplication.Status.CHANGES_REQUESTED,
        }


class ClubApplicationSerializer(serializers.ModelSerializer):
    """Read shape of a club application, with what the requesting user may do next."""

    founders = ClubApplicationFounderSerializer(many=True, read_only=True)
    club_slug = serializers.SerializerMethodField()
    confirmed_founder_count = serializers.SerializerMethodField()
    minimum_founders = serializers.SerializerMethodField()
    is_submitter = serializers.SerializerMethodField()
    can_edit = serializers.SerializerMethodField()
    can_confirm = serializers.SerializerMethodField()
    can_review = serializers.SerializerMethodField()

    class Meta:
        model = OrganizationApplication
        fields = (
            "id",
            "proposed_name",
            "proposed_slug",
            "purpose",
            "category",
            "advisor_name",
            "advisor_email",
            "status",
            "review_comment",
            "club_slug",
            "submitted_at",
            "reviewed_at",
            "created_at",
            "updated_at",
            "founders",
            "confirmed_founder_count",
            "minimum_founders",
            "is_submitter",
            "can_edit",
            "can_confirm",
            "can_review",
        )
        read_only_fields = fields

    def _viewer(self, obj: OrganizationApplication) -> _ClubApplicationViewer:
        """Return the viewer helper for one application, built once per object.

        Args:
            obj: The application.

        Returns:
            The helper that answers what the requesting user may do.
        """
        request = self.context.get("request")
        user = request.user if request is not None else None
        return _ClubApplicationViewer(obj, user)

    def get_club_slug(self, obj: OrganizationApplication) -> str | None:
        """Return the web address of the club this application created, once approved.

        Args:
            obj: The application.

        Returns:
            The club's slug, or None before approval.
        """
        club = obj.created_organization
        return club.slug if club is not None else None

    def get_confirmed_founder_count(self, obj: OrganizationApplication) -> int:
        """Count the founders who have confirmed, the submitter included.

        Args:
            obj: The application.

        Returns:
            The number of confirmed founder rows.
        """
        return sum(1 for founder in obj.founders.all() if founder.confirmed_at is not None)

    def get_minimum_founders(self, obj: OrganizationApplication) -> int:
        """Return the number of confirmed founders a submission needs.

        Args:
            obj: The application.

        Returns:
            The campus setting for the founder minimum.
        """
        return int(settings.ENGAGE_CLUB_APPLICATION_MIN_FOUNDERS)

    def get_is_submitter(self, obj: OrganizationApplication) -> bool:
        """Report whether the requesting user started this application.

        Args:
            obj: The application.

        Returns:
            True for the submitter.
        """
        return self._viewer(obj).is_submitter

    def get_can_edit(self, obj: OrganizationApplication) -> bool:
        """Report whether the requesting user may edit and send this application now.

        Args:
            obj: The application.

        Returns:
            True for the submitter while the application is a draft or has requested changes.
        """
        viewer = self._viewer(obj)
        return viewer.is_submitter and viewer.editable

    def get_can_confirm(self, obj: OrganizationApplication) -> bool:
        """Report whether the requesting user is a founder still to confirm.

        Args:
            obj: The application.

        Returns:
            True when the user is an unconfirmed founder and the application is still open.
        """
        viewer = self._viewer(obj)
        return (
            viewer.editable
            and viewer.founder_row is not None
            and viewer.founder_row.confirmed_at is None
        )

    def get_can_review(self, obj: OrganizationApplication) -> bool:
        """Report whether the requesting user may decide this application.

        Args:
            obj: The application.

        Returns:
            True for campus staff while the application is awaiting review.
        """
        viewer = self._viewer(obj)
        return (
            bool(getattr(viewer.user, "is_staff", False))
            and obj.status == OrganizationApplication.Status.SUBMITTED
        )


class ClubApplicationWriteSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for starting or changing a club application. Partial updates are allowed."""

    proposed_name = serializers.CharField(max_length=255)
    proposed_slug = serializers.SlugField(max_length=120)
    purpose = serializers.CharField(
        max_length=CLUB_APPLICATION_PURPOSE_MAX_LENGTH, required=False, allow_blank=True
    )
    category = serializers.ChoiceField(choices=Organization.Category.choices, required=False)
    advisor_name = serializers.CharField(
        max_length=CLUB_APPLICATION_ADVISOR_MAX_LENGTH, required=False, allow_blank=True
    )
    advisor_email = serializers.EmailField(required=False, allow_blank=True)


class ClubApplicationFounderAddSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for adding a founder by the exact email address of their account."""

    email = serializers.EmailField()


class ClubApplicationReviewSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for a staff decision on a submitted club application."""

    decision = serializers.ChoiceField(choices=["approve", "request_changes", "decline"])
    comment = serializers.CharField(
        max_length=CLUB_REVIEW_COMMENT_MAX_LENGTH, required=False, allow_blank=True, default=""
    )


class ClubRenewalOrganizationSerializer(serializers.ModelSerializer):
    """The club a renewal belongs to, in the staff review queue."""

    class Meta:
        model = Organization
        fields = ("slug", "name", "status")
        read_only_fields = fields


class ClubRenewalSerializer(serializers.ModelSerializer):
    """Read shape of a club renewal for a term."""

    organization = ClubRenewalOrganizationSerializer(read_only=True)
    term = TermSerializer(read_only=True)

    class Meta:
        model = OrganizationRenewal
        fields = (
            "id",
            "status",
            "organization",
            "term",
            "comment",
            "submitted_at",
            "reviewed_at",
        )
        read_only_fields = fields


class ClubRenewalStatusSerializer(serializers.Serializer[dict[str, Any]]):
    """A club's renewal position for the current term, as its officers see it."""

    club_status = serializers.CharField(read_only=True)
    term = TermSerializer(read_only=True, allow_null=True)
    window_open = serializers.BooleanField(read_only=True)
    grace_ends_on = serializers.DateField(read_only=True, allow_null=True)
    can_submit = serializers.BooleanField(read_only=True)
    renewal = ClubRenewalSerializer(read_only=True, allow_null=True)


class ClubRenewalSubmitSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for submitting a renewal. The officer must confirm the officers are up to date."""

    officers_confirmed = serializers.BooleanField()


class ClubRenewalReviewSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for a staff decision on a submitted renewal."""

    decision = serializers.ChoiceField(choices=["approve", "decline"])
    comment = serializers.CharField(
        max_length=CLUB_REVIEW_COMMENT_MAX_LENGTH, required=False, allow_blank=True, default=""
    )


class ReportSeriesPointSerializer(serializers.Serializer[dict[str, Any]]):
    """One bucket of a report series: a day, or a week starting on Monday.

    Counts are null when no day in the bucket has a rollup yet. ``active_members`` is the
    value on the bucket's last available day, not a sum.
    """

    start = serializers.DateField()
    available = serializers.BooleanField()
    events_held = serializers.IntegerField(allow_null=True)
    rsvps = serializers.IntegerField(allow_null=True)
    attendances = serializers.IntegerField(allow_null=True)
    no_shows = serializers.IntegerField(allow_null=True)
    new_members = serializers.IntegerField(allow_null=True)
    active_members = serializers.IntegerField(allow_null=True)


class CampusTotalsSerializer(serializers.Serializer[dict[str, Any]]):
    """Campus totals for the requested range. Totals are never small-number suppressed."""

    events_held = serializers.IntegerField()
    rsvps = serializers.IntegerField()
    attendances = serializers.IntegerField()
    no_shows = serializers.IntegerField()
    no_show_rate = serializers.FloatField(allow_null=True)
    unique_attendees = serializers.IntegerField()
    first_time_attendees = serializers.IntegerField()
    new_members = serializers.IntegerField()
    active_members = serializers.IntegerField(allow_null=True)


class ClubActivitySerializer(serializers.Serializer[dict[str, Any]]):
    """A club in the clubs-by-activity breakdown. A suppressed count is null.

    It is from 1 to 4, or a larger count that would give a small one away. Nothing says which.
    """

    organization_id = serializers.UUIDField()
    name = serializers.CharField()
    attendances = serializers.IntegerField(allow_null=True)
    suppressed = serializers.BooleanField()


class EventCategoryCountSerializer(serializers.Serializer[dict[str, Any]]):
    """One event category in the events-by-category breakdown, with its exact count.

    The count is of published events and not of people, so ``suppressed`` is always false.
    """

    category = serializers.CharField(allow_blank=True)
    label = serializers.CharField()  # type: ignore[assignment]
    events = serializers.IntegerField()
    suppressed = serializers.BooleanField()


class CampusReportSerializer(serializers.Serializer[dict[str, Any]]):
    """Campus analytics for staff, for the requested range."""

    start = serializers.DateField()
    end = serializers.DateField()
    granularity = serializers.ChoiceField(choices=["day", "week"])
    data_through = serializers.DateField(allow_null=True)
    days_missing = serializers.IntegerField()
    totals = CampusTotalsSerializer()
    series = ReportSeriesPointSerializer(many=True)
    clubs_by_activity = ClubActivitySerializer(many=True)
    events_by_category = EventCategoryCountSerializer(many=True)


class OrganizationTotalsSerializer(serializers.Serializer[dict[str, Any]]):
    """Exact totals for one organization. Only its managers and campus staff read them."""

    events_held = serializers.IntegerField()
    rsvps = serializers.IntegerField()
    attendances = serializers.IntegerField()
    no_shows = serializers.IntegerField()
    no_show_rate = serializers.FloatField(allow_null=True)
    unique_attendees = serializers.IntegerField()
    repeat_attendees = serializers.IntegerField()


class ImportedHistorySerializer(serializers.Serializer[dict[str, Any]]):
    """Imported past events and their attendance in the range. No other count includes them."""

    events = serializers.IntegerField()
    attendances = serializers.IntegerField()


class ReportOrganizationSerializer(serializers.Serializer[dict[str, Any]]):
    """The organization a report is about."""

    id = serializers.UUIDField()
    name = serializers.CharField()
    slug = serializers.CharField()
    kind = serializers.CharField()


class OrganizationEventSerializer(serializers.Serializer[dict[str, Any]]):
    """One recent event in an organization report, with exact counts."""

    event_id = serializers.UUIDField()
    title = serializers.CharField()
    starts_at = serializers.DateTimeField()
    rsvps = serializers.IntegerField()
    attendances = serializers.IntegerField()


class OrganizationReportSerializer(serializers.Serializer[dict[str, Any]]):
    """Analytics for one club or course space, for the requested range."""

    organization = ReportOrganizationSerializer()
    start = serializers.DateField()
    end = serializers.DateField()
    granularity = serializers.ChoiceField(choices=["day", "week"])
    data_through = serializers.DateField(allow_null=True)
    days_missing = serializers.IntegerField()
    totals = OrganizationTotalsSerializer()
    imported_history = ImportedHistorySerializer()
    series = ReportSeriesPointSerializer(many=True)
    events = OrganizationEventSerializer(many=True)


class ContentReportCreateSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for filing a report on an update, event or club."""

    target_type = serializers.ChoiceField(choices=ContentReport.TargetType.choices)
    target_id = serializers.UUIDField()
    reason = serializers.ChoiceField(choices=ContentReport.Reason.choices)
    details = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        max_length=REPORT_DETAILS_MAX_LENGTH,
    )


class ContentReportSerializer(serializers.ModelSerializer):
    """The report the reporter gets back. It never shows who handled it or the staff note."""

    class Meta:
        model = ContentReport
        fields = ("id", "target_type", "target_id", "reason", "status", "created_at")


class ContentReportQueueItemSerializer(serializers.Serializer):
    """One reported item on the staff queue, with its open reports summarized."""

    target_type = serializers.ChoiceField(choices=ContentReport.TargetType.choices, read_only=True)
    target_id = serializers.UUIDField(read_only=True)
    target_title = serializers.CharField(read_only=True)
    target_path = serializers.CharField(read_only=True)
    target_state = serializers.CharField(read_only=True)
    open_count = serializers.IntegerField(read_only=True)
    reason_counts = serializers.DictField(child=serializers.IntegerField(), read_only=True)
    latest_reason = serializers.ChoiceField(choices=ContentReport.Reason.choices, read_only=True)
    latest_details = serializers.CharField(read_only=True)
    latest_reported_at = serializers.DateTimeField(read_only=True)
    latest_report_id = serializers.UUIDField(read_only=True)


class ContentReportResolveSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for resolving the open reports on one item."""

    action = serializers.ChoiceField(choices=ContentReport.ResolveAction.choices)
    note = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        max_length=REPORT_NOTE_MAX_LENGTH,
    )


class ContentReportResolvedSerializer(serializers.Serializer[dict[str, Any]]):
    """How many open reports a resolution closed."""

    resolved = serializers.IntegerField(read_only=True)


class EventFeedbackWriteSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for sending feedback: a rating from 1 to 5 and an optional comment."""

    rating = serializers.IntegerField(min_value=1, max_value=5)
    comment = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        max_length=COMMENT_MAX,
    )


class EventFeedbackStateSerializer(serializers.Serializer):
    """The signed-in student's feedback on one event: whether they can still send it."""

    can_give = serializers.BooleanField()
    closes_at = serializers.DateTimeField()
    rating = serializers.IntegerField(allow_null=True)
    comment = serializers.CharField(allow_blank=True)


class EventFeedbackSummarySerializer(serializers.Serializer):
    """The feedback summary for managers, without names. Keys are null below the threshold."""

    response_count = serializers.IntegerField()
    minimum_shown = serializers.IntegerField()
    average = serializers.FloatField(allow_null=True)
    distribution = serializers.DictField(child=serializers.IntegerField(), allow_null=True)
    comments = serializers.ListField(child=serializers.CharField(), allow_null=True)


class SetupCheckSerializer(serializers.Serializer[dict[str, Any]]):
    """One finding of the checks that ``engage_doctor`` also runs, in words for a browser."""

    check = serializers.CharField()
    title = serializers.CharField()
    level = serializers.ChoiceField(choices=["ok", "info", "warn", "fail"])
    message = serializers.CharField()
    doc_url = serializers.URLField()


class SetupChecklistItemSerializer(serializers.Serializer[ItemStatus]):
    """One item of the first-run checklist. The acknowledgement fields are for manual items."""

    key = serializers.CharField(source="item.key")
    title = serializers.CharField(source="item.title")
    todo = serializers.CharField(source="item.todo")
    state = serializers.ChoiceField(choices=ITEM_STATES)
    manual = serializers.SerializerMethodField()
    doc_url = serializers.SerializerMethodField()
    acknowledged_by = serializers.SerializerMethodField()
    acknowledged_at = serializers.DateTimeField(
        source="acknowledgement.acknowledged_at", default=None, allow_null=True
    )
    note = serializers.CharField(source="acknowledgement.note", default="", allow_blank=True)

    def get_manual(self, status: ItemStatus) -> bool:
        """Say whether only a person can tell that the item is done.

        Args:
            status: The item with its state.

        Returns:
            True for an item that staff mark themselves.
        """
        return status.item.is_done is None

    def get_doc_url(self, status: ItemStatus) -> str:
        """Return the address of the docs about this item.

        Args:
            status: The item with its state.

        Returns:
            A public address.
        """
        return doc_url(status.item.doc)

    def get_acknowledged_by(self, status: ItemStatus) -> str | None:
        """Name the staff member who marked the item as done.

        Args:
            status: The item with its state.

        Returns:
            The name, or None when nobody marked it or the account is gone.
        """
        row = status.acknowledgement
        return row.acknowledged_by.display_name if row and row.acknowledged_by else None


class SetupNetworkRunSerializer(serializers.Serializer[HealthCheckRun]):
    """One test of the connections to the LMS.

    Until it is finished, ``results`` holds the findings of the test before it.
    """

    state = serializers.ChoiceField(choices=RUN_STATES)
    created_at = serializers.DateTimeField()
    finished_at = serializers.DateTimeField(allow_null=True)
    results = SetupCheckSerializer(many=True)


class SetupHealthSerializer(serializers.Serializer[dict[str, Any]]):
    """What the setup page shows."""

    generated_at = serializers.DateTimeField()
    checks = SetupCheckSerializer(many=True)
    checklist = SetupChecklistItemSerializer(many=True)
    latest_network_run = SetupNetworkRunSerializer(allow_null=True)


class SetupAcknowledgeSerializer(serializers.Serializer[dict[str, Any]]):
    """Input for marking a manual checklist item as done."""

    key = serializers.ChoiceField(choices=MANUAL_KEYS)
    note = serializers.CharField(required=False, allow_blank=True, default="", max_length=300)


class ImportBatchSerializer(serializers.ModelSerializer):
    """An import: its file, where it stands, and how many rows had which result.

    ``mapping`` is a suggestion until staff save it. A column that staff left out has an empty
    field, also in the suggestion for the next file of the same system. ``counts`` says what is
    expected once the rows are checked, and what happened once they are applied.
    ``counts.written`` is how many rows the import has created or updated so far, or connected to
    an account that existed, also when it failed or was cancelled after that. ``counts.remarks``
    is how many rows that create or update something have a remark that staff should read. Before
    the first check ``counts`` is empty.
    """

    mapping = serializers.DictField(child=serializers.CharField(), read_only=True)
    headers = serializers.ListField(child=serializers.CharField(), read_only=True)
    counts = serializers.DictField(child=serializers.IntegerField(), read_only=True)
    sign_in_name = serializers.SerializerMethodField(
        help_text="The sign-in that the people of the file use. Empty for other kinds of file."
    )
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ImportBatch
        fields = (
            "id",
            "kind",
            "source_key",
            "source_label",
            "sign_in_name",
            "original_filename",
            "status",
            "headers",
            "mapping",
            "counts",
            "error_message",
            "created_by_name",
            "created_at",
            "validated_at",
            "applied_at",
            "finished_at",
        )
        read_only_fields = fields

    def get_sign_in_name(self, obj: ImportBatch) -> str:
        """Return the name of the login provider or LTI platform."""
        return str(obj.login_provider or obj.lti_registration or "")

    def get_created_by_name(self, obj: ImportBatch) -> str:
        """Return who uploaded the file. An erased account has no name."""
        return str(obj.created_by or "")


class ImportBatchCreateSerializer(serializers.Serializer[dict[str, Any]]):
    """Multipart fields for uploading a file to import."""

    file = serializers.FileField(allow_empty_file=False)
    kind = serializers.ChoiceField(choices=ImportKind.choices)
    source_key = serializers.SlugField(
        max_length=64, help_text="Short name of the other system. Its ids are unique within it."
    )
    source_label = serializers.CharField(
        max_length=200, help_text="Name of the other system, shown on imported history."
    )
    login_provider_id = serializers.PrimaryKeyRelatedField(
        queryset=LoginProvider.objects.all(), required=False, allow_null=True
    )
    lti_registration_id = serializers.PrimaryKeyRelatedField(
        queryset=LTIRegistration.objects.all(), required=False, allow_null=True
    )

    def validate_login_provider_id(self, value: LoginProvider | None) -> LoginProvider | None:
        """Refuse a login provider that is turned off."""
        if problem := closed_sign_in(value):
            raise serializers.ValidationError(problem)
        return value

    def validate_lti_registration_id(self, value: LTIRegistration | None) -> LTIRegistration | None:
        """Refuse an LTI registration that is turned off or waits for approval."""
        if problem := closed_sign_in(value):
            raise serializers.ValidationError(problem)
        return value

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Require one sign-in for a file of people, and none for other files."""
        chosen = [name for name in ("login_provider_id", "lti_registration_id") if attrs.get(name)]
        if attrs["kind"] == ImportKind.PEOPLE and len(chosen) != 1:
            raise serializers.ValidationError(
                {"login_provider_id": "Choose the one sign-in that these people use."}
            )
        if attrs["kind"] != ImportKind.PEOPLE and chosen:
            raise serializers.ValidationError({chosen[0]: "Only a file of people needs a sign-in."})
        return attrs


class ImportMappingSerializer(serializers.Serializer[dict[str, Any]]):
    """Which column is which field."""

    mapping = serializers.DictField(
        child=serializers.CharField(allow_blank=True),
        help_text="Column name to field name. An empty field leaves the column out.",
    )


class ImportApplySerializer(serializers.Serializer[dict[str, Any]]):
    """Which check of the rows is applied."""

    validated_at = serializers.DateTimeField(
        help_text="The value of the import that was reviewed. A later check is refused."
    )


class ImportRowNoteSerializer(serializers.Serializer[dict[str, str]]):
    """One problem or remark about a row. An empty ``field`` means the whole row."""

    field = serializers.CharField(read_only=True)
    code = serializers.CharField(read_only=True)
    message = serializers.CharField(read_only=True)


class ImportRowSerializer(serializers.ModelSerializer):
    """A row of an import, with what it does. This is the only place that shows ``email_hint``."""

    values = serializers.DictField(read_only=True)
    errors = ImportRowNoteSerializer(many=True, read_only=True)  # type: ignore[assignment]
    changed = serializers.ListField(
        child=serializers.CharField(),
        read_only=True,
        help_text="The fields that an update changes. Empty for other rows.",
    )
    matches = serializers.SerializerMethodField(
        help_text=(
            "Names of what Engage has now for the IDs in the row, as ``club``, ``person`` and "
            "``event``. One that was not found is left out."
        )
    )

    class Meta:
        model = ImportRow
        fields = ("row_number", "action", "values", "errors", "changed", "matches", "applied_at")
        read_only_fields = fields

    @extend_schema_field(serializers.DictField(child=serializers.CharField()))
    def get_matches(self, obj: ImportRow) -> dict[str, str]:
        """Return the names for this row. The view looks up those of a whole page at once."""
        matches: dict[int, dict[str, str]] = self.context["matches"]
        return matches[obj.pk]


class ImportedSeatSerializer(serializers.ModelSerializer):
    """An officer seat from a file, with the decision of campus staff."""

    organization = OrganizationShortSerializer(source="membership.organization", read_only=True)
    member_name = serializers.CharField(source="membership.user.display_name", read_only=True)
    has_signed_in = serializers.SerializerMethodField()
    term_name = serializers.CharField(source="term.name", default="", read_only=True)
    ends_on = serializers.SerializerMethodField()

    class Meta:
        model = ImportedSeat
        fields = (
            "id",
            "organization",
            "member_name",
            "has_signed_in",
            "source_label",
            "officer_title",
            "term_name",
            "ends_on",
            "outcome",
            "skip_reason",
        )
        read_only_fields = fields

    def get_has_signed_in(self, obj: ImportedSeat) -> bool:
        """Return whether anyone has used the member's account."""
        return obj.membership.user.unclaimed_since is None

    @extend_schema_field(serializers.DateField(allow_null=True))
    def get_ends_on(self, obj: ImportedSeat) -> str | None:
        """Return the last day of the seat: its own, or that of its term."""
        day = obj.ends_on or (obj.term.ends_on if obj.term is not None else None)
        return day.isoformat() if day is not None else None


class ImportSeatDecisionSerializer(serializers.Serializer[dict[str, Any]]):
    """Request body that approves or declines officer seats."""

    seat_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), allow_empty=False, max_length=200
    )
    approve = serializers.BooleanField()


class ImportColumnSerializer(serializers.Serializer[dict[str, Any]]):
    """A field that a column can be set to."""

    name = serializers.CharField(read_only=True)
    required = serializers.BooleanField(read_only=True)  # type: ignore[assignment]


class ImportKindOptionSerializer(serializers.Serializer[dict[str, Any]]):
    """A kind of file and its fields."""

    kind = serializers.ChoiceField(choices=ImportKind.choices, read_only=True)
    columns = ImportColumnSerializer(many=True, read_only=True)


class ImportSourceSerializer(serializers.Serializer[dict[str, Any]]):
    """A system that something was imported from before."""

    source_key = serializers.CharField(read_only=True)
    source_label = serializers.CharField(read_only=True)


class ImportSignInSerializer(serializers.Serializer[Any]):
    """A sign-in that the people of a file can use."""

    id = serializers.UUIDField(read_only=True)
    name = serializers.CharField(source="__str__", read_only=True)


class ImportChoicesSerializer(serializers.Serializer[dict[str, Any]]):
    """What staff can choose when they upload a file and set its columns."""

    kinds = ImportKindOptionSerializer(many=True, read_only=True)
    sources = ImportSourceSerializer(many=True, read_only=True)
    login_providers = ImportSignInSerializer(many=True, read_only=True)
    lti_registrations = ImportSignInSerializer(many=True, read_only=True)
    campus_time_zone = serializers.CharField(
        read_only=True, help_text="The zone of a time that has neither an offset nor a zone."
    )
