"""DRF serializers for Engage models, public payloads, and write inputs."""

from __future__ import annotations

from rest_framework import serializers

from engage.accounts.models import User
from engage.events.models import Attendance, Event, Registration
from engage.organizations.models import Membership, Organization
from engage.organizations.services import _is_staff, can_manage_organization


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


class OrganizationListSerializer(OrganizationFlagsSerializer):
    """Serializer for organization catalog list items with member count and caller flags."""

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
            "is_member",
            "is_officer",
            "can_manage",
            "membership_status",
        )
        read_only_fields = fields


class OrganizationDetailSerializer(OrganizationFlagsSerializer):
    """Detailed serializer for organization profile with caller membership flags."""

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
            "can_manage",
            "membership_status",
        )
        read_only_fields = fields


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


class EventListSerializer(serializers.ModelSerializer):
    """Serializer for listing campus events with computed registration counts."""

    organization = OrganizationShortSerializer(read_only=True)
    active_registrations_count = serializers.SerializerMethodField()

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
            "active_registrations_count",
        )
        read_only_fields = fields

    def get_active_registrations_count(self, obj: Event) -> int:
        """Compute the count of active registrations for the event.

        Args:
            obj: The Event instance.

        Returns:
            Count of registered attendees.
        """
        return (
            getattr(obj, "active_reg_count", None)
            or obj.registrations.filter(status=Registration.Status.REGISTERED).count()
        )

    def get_registered_count(self, obj: Event) -> int:
        """Compatibility alias for active registrations count.

        Args:
            obj: The Event instance.

        Returns:
            Count of registered attendees.
        """
        return self.get_active_registrations_count(obj)


class EventDetailSerializer(serializers.ModelSerializer):
    """Detailed serializer for campus event with caller registration state."""

    organization = OrganizationShortSerializer(read_only=True)
    active_registrations_count = serializers.SerializerMethodField()
    is_registered = serializers.SerializerMethodField()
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
            "is_registered",
            "active_registrations_count",
        )
        read_only_fields = fields

    def get_active_registrations_count(self, obj: Event) -> int:
        """Compute the count of active registrations for the event.

        Args:
            obj: The Event instance.

        Returns:
            Count of registered attendees.
        """
        return obj.registrations.filter(status=Registration.Status.REGISTERED).count()

    def get_is_registered(self, obj: Event) -> bool:
        """Check whether the requesting user is registered for the event.

        Args:
            obj: The Event instance.

        Returns:
            True if requesting user has an active registration, False otherwise.
        """
        request = self.context.get("request")
        if not request or not request.user.is_authenticated:
            return False
        return obj.registrations.filter(
            user=request.user, status=Registration.Status.REGISTERED
        ).exists()

    def get_checkin_pin(self, obj: Event) -> str:
        """Return check-in PIN only if requesting user has manager permissions.

        Args:
            obj: The Event instance.

        Returns:
            PIN code string if authorized, otherwise empty string.
        """
        request = self.context.get("request")
        if not request or not request.user.is_authenticated:
            return ""
        if can_manage_organization(request.user, obj.organization):
            return obj.checkin_pin
        return ""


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
            "checkin_pin",
        )


class RegistrationSerializer(serializers.ModelSerializer):
    """Serializer for event attendee registrations."""

    event = EventListSerializer(read_only=True)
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
