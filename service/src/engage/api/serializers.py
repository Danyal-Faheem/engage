"""DRF serializers for Engage models, public payloads, and write inputs."""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

from engage.accounts.models import User
from engage.events.models import Attendance, Event, Registration
from engage.organizations.models import Membership, Organization
from engage.organizations.services import can_manage_organization


class UserMeSerializer(serializers.ModelSerializer):
    """Serializer for current authenticated user profile."""

    class Meta:
        model = User
        fields = ("id", "email", "display_name", "is_staff", "date_joined")
        read_only_fields = fields


class OrganizationShortSerializer(serializers.ModelSerializer):
    """Compact summary serializer for nested organization references."""

    class Meta:
        model = Organization
        fields = ("id", "slug", "name", "category", "logo_url")
        read_only_fields = fields


class OrganizationListSerializer(serializers.ModelSerializer):
    """Serializer for organization catalog list items with computed member count."""

    member_count = serializers.SerializerMethodField()

    class Meta:
        model = Organization
        fields = (
            "id",
            "slug",
            "name",
            "category",
            "tagline",
            "logo_url",
            "visibility",
            "status",
            "membership_policy",
            "member_count",
        )
        read_only_fields = fields

    def get_member_count(self, obj: Organization) -> int:
        """Compute the count of active members for the organization.

        Args:
            obj: The Organization instance.

        Returns:
            Count of active members.
        """
        return (
            getattr(obj, "active_member_count", None)
            or obj.memberships.filter(state=Membership.State.ACTIVE).count()
        )


class OrganizationDetailSerializer(serializers.ModelSerializer):
    """Detailed serializer for organization profile with caller membership state."""

    member_count = serializers.SerializerMethodField()
    is_member = serializers.SerializerMethodField()
    is_officer = serializers.SerializerMethodField()

    class Meta:
        model = Organization
        fields = (
            "id",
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
            "status",
            "membership_policy",
            "created_at",
            "updated_at",
            "member_count",
            "is_member",
            "is_officer",
        )
        read_only_fields = fields

    def get_member_count(self, obj: Organization) -> int:
        """Return the active member count for the organization.

        Args:
            obj: The Organization instance.

        Returns:
            Integer active member count.
        """
        return obj.memberships.filter(state=Membership.State.ACTIVE).count()

    def get_is_member(self, obj: Organization) -> bool:
        """Check whether the requesting user is an active member.

        Args:
            obj: The Organization instance.

        Returns:
            True if requesting user is an active member, False otherwise.
        """
        request = self.context.get("request")
        if not request or not request.user.is_authenticated:
            return False
        return obj.memberships.filter(user=request.user, state=Membership.State.ACTIVE).exists()

    def get_is_officer(self, obj: Organization) -> bool:
        """Check whether the requesting user is an active officer or manager.

        Args:
            obj: The Organization instance.

        Returns:
            True if requesting user has management rights, False otherwise.
        """
        request = self.context.get("request")
        if not request or not request.user.is_authenticated:
            return False
        return can_manage_organization(request.user, obj)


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


class MembershipSerializer(serializers.ModelSerializer):
    """Serializer for organization membership relationships."""

    organization = OrganizationShortSerializer(read_only=True)
    user = UserMeSerializer(read_only=True)

    class Meta:
        model = Membership
        fields = (
            "id",
            "organization",
            "user",
            "role",
            "state",
            "officer_title",
            "created_at",
        )
        read_only_fields = fields


class PublicMemberSerializer(serializers.ModelSerializer):
    """Public roster serializer exposing only non-sensitive member fields."""

    user_id = serializers.UUIDField(source="user.id", read_only=True)
    display_name = serializers.CharField(source="user.display_name", read_only=True)

    class Meta:
        model = Membership
        fields = (
            "id",
            "user_id",
            "display_name",
            "role",
            "officer_title",
            "created_at",
        )
        read_only_fields = fields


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


class EventSummarySerializer(serializers.ModelSerializer):
    """Compact campus event representation nested in registrations and attendances."""

    organization = OrganizationShortSerializer(read_only=True)

    class Meta:
        model = Event
        fields = EVENT_SUMMARY_FIELDS
        read_only_fields = fields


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
    registration_status = serializers.CharField(
        source="viewer_registration_status", read_only=True, allow_null=True
    )
    is_registered = serializers.SerializerMethodField()
    can_manage = serializers.SerializerMethodField()
    spots_left = serializers.SerializerMethodField()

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
        return max(obj.capacity - _annotation(obj, "active_reg_count"), 0)


class EventListSerializer(EventViewerSerializer):
    """Serializer for listing campus events with per-viewer registration flags."""

    class Meta:
        model = Event
        fields = (
            *EVENT_SUMMARY_FIELDS,
            "active_registrations_count",
            "registration_status",
            "is_registered",
            "can_manage",
            "spots_left",
        )
        read_only_fields = fields


class EventDetailSerializer(EventViewerSerializer):
    """Detailed serializer for campus event with caller registration state and PIN."""

    checkin_pin = serializers.SerializerMethodField()

    class Meta:
        model = Event
        fields = (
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
            "checkin_pin",
            "created_at",
            "registration_status",
            "is_registered",
            "can_manage",
            "spots_left",
            "active_registrations_count",
        )
        read_only_fields = fields

    def get_checkin_pin(self, obj: Event) -> str:
        """Return the check-in PIN only to users who may manage the event.

        Args:
            obj: The Event instance.

        Returns:
            PIN code string if authorized, otherwise empty string.
        """
        return obj.checkin_pin if self.get_can_manage(obj) else ""


class EventWriteSerializer(serializers.ModelSerializer):
    """Serializer for creating and modifying event records."""

    organization = serializers.PrimaryKeyRelatedField(queryset=Organization.objects.all())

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
            "capacity",
        )
        read_only_fields = ("status",)


class RegistrationSerializer(serializers.ModelSerializer):
    """Serializer for event attendee registrations."""

    event = EventSummarySerializer(read_only=True)
    user = UserMeSerializer(read_only=True)

    class Meta:
        model = Registration
        fields = ("id", "event", "user", "status", "registered_at")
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
            "created_at",
        )
        read_only_fields = fields
