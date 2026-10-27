"""REST API views and viewsets for campus accounts, organizations, and events."""

from __future__ import annotations

from typing import Any, cast

from django.db.models import Count, Q, QuerySet
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from engage.accounts.models import User
from engage.events.models import Attendance, Event, Registration
from engage.events.services import (
    _require_event_manager,
    associate_event,
    cancel_event,
    cancel_registration,
    check_in_registration,
    create_event,
    publish_event,
    register_for_event,
    restore_attendance,
    rotate_checkin_pin,
    self_check_in,
    update_event,
    visible_events_for,
    void_attendance,
    with_active_registration_count,
    with_viewer_state,
)
from engage.organizations.models import Membership, Organization
from engage.organizations.services import (
    _is_staff,
    appoint_officer,
    associate_organization,
    can_manage_organization,
    create_organization,
    leave_membership,
    remove_officer_role,
    request_membership,
    update_organization,
    visible_organizations_for,
)

from .serializers import (
    AttendanceSerializer,
    EventDetailSerializer,
    EventListSerializer,
    EventWriteSerializer,
    MembershipSerializer,
    OrganizationDetailSerializer,
    OrganizationListSerializer,
    OrganizationWriteSerializer,
    PublicMemberSerializer,
    RegistrationSerializer,
    UserMeSerializer,
)


class AuthMeView(APIView):
    """Return currently authenticated user and active launch context."""

    permission_classes = [IsAuthenticated]
    serializer_class = UserMeSerializer

    def get(self, request: Request) -> Response:
        """Retrieve profile data and LTI context for current session.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response containing user profile and launch context ID/title.
        """
        data = UserMeSerializer(request.user).data
        launch_context = getattr(request, "launch_context", None)
        if launch_context is not None:
            data["context_id"] = str(launch_context.pk)
            data["context_title"] = launch_context.title
        else:
            data["context_id"] = None
            data["context_title"] = None
        return Response(data)


class MyInvolvementView(APIView):
    """Return current user's memberships, registered events, and attendances."""

    permission_classes = [IsAuthenticated]

    def get(self, request: Request) -> Response:
        """Retrieve all active involvements for the current authenticated user.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response dictionary containing memberships, registrations, and attendances.
        """
        user = cast(User, request.user)
        memberships = (
            Membership.objects.filter(
                user=user,
                state__in=[Membership.State.ACTIVE, Membership.State.PENDING],
            )
            .select_related("organization")
            .order_by("organization__name")
        )
        registrations = (
            Registration.objects.filter(
                user=user,
                status=Registration.Status.REGISTERED,
            )
            .select_related("event__organization", "user")
            .order_by("event__starts_at")
        )
        attendances = (
            Attendance.objects.filter(
                registration__user=user,
            )
            .select_related(
                "registration__event__organization", "registration__user", "checked_in_by"
            )
            .order_by("-checked_in_at")
        )

        return Response(
            {
                "memberships": MembershipSerializer(
                    memberships, many=True, context={"request": request}
                ).data,
                "registrations": RegistrationSerializer(
                    registrations, many=True, context={"request": request}
                ).data,
                "attendances": AttendanceSerializer(
                    attendances, many=True, context={"request": request}
                ).data,
            }
        )


class OrganizationViewSet(viewsets.ModelViewSet):
    """List, retrieve, create, and manage campus organizations."""

    permission_classes = [IsAuthenticated]
    filterset_fields = ["category", "visibility", "status", "membership_policy"]
    search_fields = ["name", "description", "tagline", "slug"]
    ordering_fields = ["name", "created_at"]
    ordering = ["name"]

    def get_queryset(self) -> QuerySet[Organization]:
        """Return organizations visible to the caller annotated with member counts.

        Returns:
            QuerySet of visible Organization instances.
        """
        user = cast(User, self.request.user)
        context = getattr(self.request, "launch_context", None)
        return visible_organizations_for(user, context=context).annotate(
            active_member_count=Count(
                "memberships", filter=Q(memberships__state=Membership.State.ACTIVE)
            )
        )

    def get_serializer_class(self) -> type:
        """Select serializer class based on the current action.

        Returns:
            Serializer class appropriate for the action.
        """
        if self.action == "list":
            return OrganizationListSerializer
        if self.action in ("create", "update", "partial_update"):
            return OrganizationWriteSerializer
        return OrganizationDetailSerializer

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Create a new campus organization via the service layer.

        Args:
            request: The incoming HTTP request.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Returns:
            Response containing the created organization details.
        """
        user = cast(User, request.user)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        org = create_organization(
            actor=user,
            slug=data["slug"],
            name=data["name"],
            description=data.get("description", ""),
            category=data.get("category", Organization.Category.ACADEMIC),
            tagline=data.get("tagline", ""),
            logo_url=data.get("logo_url", ""),
            cover_image_url=data.get("cover_image_url", ""),
            contact_email=data.get("contact_email", ""),
            website_url=data.get("website_url", ""),
            visibility=data.get("visibility", Organization.Visibility.LISTED),
            membership_policy=data.get("membership_policy", Organization.MembershipPolicy.OPEN),
        )
        return Response(
            OrganizationDetailSerializer(org, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )

    def update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Update organization details via the service layer.

        Args:
            request: The incoming HTTP request.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Returns:
            Response containing the updated organization details.
        """
        user = cast(User, request.user)
        org = self.get_object()
        partial = kwargs.get("partial", False)
        serializer = self.get_serializer(org, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        updated = update_organization(user, org, **serializer.validated_data)
        return Response(OrganizationDetailSerializer(updated, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def join(self, request: Request, pk: str | None = None) -> Response:
        """Request membership in the organization.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key.

        Returns:
            Response containing the resulting membership record.
        """
        user = cast(User, request.user)
        org = self.get_object()
        membership = request_membership(org, user)
        return Response(
            MembershipSerializer(membership, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"])
    def leave(self, request: Request, pk: str | None = None) -> Response:
        """Leave the organization voluntarily.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key.

        Returns:
            Response containing the left membership record.

        Raises:
            NotFound: If user has no active or pending membership.
        """
        user = cast(User, request.user)
        org = self.get_object()
        membership = Membership.objects.filter(
            organization=org,
            user=user,
            state__in=[Membership.State.ACTIVE, Membership.State.PENDING],
        ).first()
        if not membership:
            raise NotFound("No active or pending membership found in this organization.")
        left = leave_membership(user, membership)
        return Response(MembershipSerializer(left, context={"request": request}).data)

    @action(detail=True, methods=["get"])
    def members(self, request: Request, pk: str | None = None) -> Response:
        """List active members of the organization with role-dependent details.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key.

        Returns:
            Response containing list of member records.
        """
        user = cast(User, request.user)
        org = self.get_object()
        memberships = (
            Membership.objects.filter(organization=org, state=Membership.State.ACTIVE)
            .select_related("user")
            .order_by("user__display_name")
        )
        if _is_staff(user) or can_manage_organization(user, org):
            return Response(
                MembershipSerializer(memberships, many=True, context={"request": request}).data
            )
        return Response(
            PublicMemberSerializer(memberships, many=True, context={"request": request}).data
        )

    @action(detail=True, methods=["post"], url_path="associate-context")
    def associate_context(self, request: Request, pk: str | None = None) -> Response:
        """Associate the organization with an active LTI course context.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key.

        Returns:
            Response confirming association.

        Raises:
            ValidationError: If no active LTI context is bound to request.
        """
        user = cast(User, request.user)
        org = self.get_object()
        context = getattr(request, "lti_context", None) or getattr(request, "launch_context", None)
        if not context:
            raise ValidationError("An active LTI context is required to associate.")
        grant = getattr(request, "launch_grant", None)
        session_key = getattr(grant, "session_key", None) or getattr(
            getattr(request, "session", None), "session_key", None
        )
        associate_organization(
            user,
            context,
            org,
            launch_grant=grant,
            current_session_key=session_key,
        )
        return Response(
            {"detail": "Organization associated with context.", "context_id": str(context.pk)},
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"], url_path="appoint-officer")
    def appoint_officer(self, request: Request, pk: str | None = None) -> Response:
        """Promote a member to officer role within the organization.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key.

        Returns:
            Response with updated membership record.

        Raises:
            ValidationError: If neither user_id nor membership_id is provided.
            NotFound: If target membership cannot be found.
        """
        user = cast(User, request.user)
        org = self.get_object()
        user_id = request.data.get("user_id")
        membership_id = request.data.get("membership_id")
        title = request.data.get("officer_title", "")
        if membership_id:
            membership = Membership.objects.filter(pk=membership_id, organization=org).first()
        elif user_id:
            membership = Membership.objects.filter(user_id=user_id, organization=org).first()
        else:
            raise ValidationError("Either 'user_id' or 'membership_id' is required.")
        if not membership:
            raise NotFound("Membership not found.")
        updated = appoint_officer(user, membership, title=title)
        return Response(MembershipSerializer(updated, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="remove-officer")
    def remove_officer(self, request: Request, pk: str | None = None) -> Response:
        """Demote an officer back to regular member status.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key.

        Returns:
            Response with updated membership record.

        Raises:
            ValidationError: If neither user_id nor membership_id is provided.
            NotFound: If target membership cannot be found.
        """
        user = cast(User, request.user)
        org = self.get_object()
        user_id = request.data.get("user_id")
        membership_id = request.data.get("membership_id")
        if membership_id:
            membership = Membership.objects.filter(pk=membership_id, organization=org).first()
        elif user_id:
            membership = Membership.objects.filter(user_id=user_id, organization=org).first()
        else:
            raise ValidationError("Either 'user_id' or 'membership_id' is required.")
        if not membership:
            raise NotFound("Membership not found.")
        updated = remove_officer_role(user, membership)
        return Response(MembershipSerializer(updated, context={"request": request}).data)


class MembershipViewSet(viewsets.ReadOnlyModelViewSet):
    """Inspect and manage individual memberships."""

    permission_classes = [IsAuthenticated]
    serializer_class = MembershipSerializer

    def get_queryset(self) -> QuerySet[Membership]:
        """Return memberships for caller or all for campus staff.

        Returns:
            QuerySet of Membership instances.
        """
        user = cast(User, self.request.user)
        if getattr(user, "is_staff", False):
            return Membership.objects.all().select_related("organization", "user")
        return (
            Membership.objects.filter(user=user)
            .select_related("organization", "user")
            .order_by("organization__name")
        )

    @action(detail=True, methods=["post"])
    def leave(self, request: Request, pk: str | None = None) -> Response:
        """Relinquish the specified membership.

        Args:
            request: The incoming HTTP request.
            pk: Membership primary key.

        Returns:
            Response with updated membership record.
        """
        user = cast(User, request.user)
        membership = self.get_object()
        left = leave_membership(user, membership)
        return Response(MembershipSerializer(left, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="appoint-officer")
    def appoint_officer(self, request: Request, pk: str | None = None) -> Response:
        """Promote membership to officer role.

        Args:
            request: The incoming HTTP request.
            pk: Membership primary key.

        Returns:
            Response with updated membership record.
        """
        user = cast(User, request.user)
        membership = self.get_object()
        title = request.data.get("officer_title", "")
        updated = appoint_officer(user, membership, title=title)
        return Response(MembershipSerializer(updated, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="remove-officer")
    def remove_officer(self, request: Request, pk: str | None = None) -> Response:
        """Demote membership from officer back to standard member.

        Args:
            request: The incoming HTTP request.
            pk: Membership primary key.

        Returns:
            Response with updated membership record.
        """
        user = cast(User, request.user)
        membership = self.get_object()
        updated = remove_officer_role(user, membership)
        return Response(MembershipSerializer(updated, context={"request": request}).data)


class EventViewSet(viewsets.ModelViewSet):
    """List, retrieve, create, and manage campus events."""

    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "post", "put", "patch", "head", "options"]
    filterset_fields = ["category", "audience", "status", "organization"]
    search_fields = ["title", "description", "location"]
    ordering_fields = ["starts_at", "title"]
    ordering = ["starts_at"]
    throttle_scope = None

    def get_queryset(self) -> QuerySet[Event]:
        """Return visible events annotated with active registration counts.

        Returns:
            QuerySet of visible Event instances.
        """
        user = cast(User, self.request.user)
        context = getattr(self.request, "launch_context", None)
        return with_viewer_state(
            with_active_registration_count(
                visible_events_for(user, context=context).select_related("organization")
            ),
            user,
        )

    def _reloaded(self, event: Event) -> Event:
        """Reload an event with the list annotations after a write.

        Args:
            event: Event instance returned by a service.

        Returns:
            Event with active registration count annotated.
        """
        return with_viewer_state(
            with_active_registration_count(Event.objects.select_related("organization")),
            cast(User, self.request.user),
        ).get(pk=event.pk)

    def get_serializer_class(self) -> type:
        """Select serializer class based on the current action.

        Returns:
            Serializer class appropriate for the action.
        """
        if self.action == "list":
            return EventListSerializer
        if self.action in ("create", "update", "partial_update"):
            return EventWriteSerializer
        return EventDetailSerializer

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Create a new event via the service layer.

        Args:
            request: The incoming HTTP request.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Returns:
            Response containing created event details.
        """
        user = cast(User, request.user)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        event = create_event(
            actor=user,
            organization=data["organization"],
            title=data["title"],
            starts_at=data["starts_at"],
            ends_at=data["ends_at"],
            description=data.get("description", ""),
            category=data.get("category", Event.Category.WORKSHOP),
            status=data.get("status", Event.Status.DRAFT),
            audience=data.get("audience", Event.Audience.CAMPUS),
            event_timezone=data.get("timezone", "UTC"),
            location=data.get("location", ""),
            capacity=data.get("capacity"),
        )
        return Response(
            EventDetailSerializer(self._reloaded(event), context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )

    def update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Update event details via the service layer.

        Args:
            request: The incoming HTTP request.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Returns:
            Response containing updated event details.
        """
        user = cast(User, request.user)
        event = self.get_object()
        partial = kwargs.get("partial", False)
        serializer = self.get_serializer(event, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        changes = serializer.validated_data.copy()
        changes.pop("organization", None)
        updated = update_event(user, event, **changes)
        return Response(
            EventDetailSerializer(self._reloaded(updated), context={"request": request}).data
        )

    @action(detail=True, methods=["post"])
    def rsvp(self, request: Request, pk: str | None = None) -> Response:
        """Register the caller as an attendee for the event.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response containing registration record.
        """
        user = cast(User, request.user)
        event = self.get_object()
        reg = register_for_event(event, user)
        return Response(
            RegistrationSerializer(reg, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"])
    def publish(self, request: Request, pk: str | None = None) -> Response:
        """Publish a draft event (event managers only).

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response containing the published event.
        """
        user = cast(User, request.user)
        published = publish_event(user, self.get_object())
        return Response(
            EventDetailSerializer(self._reloaded(published), context={"request": request}).data
        )

    @action(detail=True, methods=["post"])
    def cancel(self, request: Request, pk: str | None = None) -> Response:
        """Cancel a published event and release its registrations (event managers only).

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response containing the cancelled event.
        """
        user = cast(User, request.user)
        cancelled = cancel_event(user, self.get_object())
        return Response(
            EventDetailSerializer(self._reloaded(cancelled), context={"request": request}).data
        )

    @action(detail=True, methods=["post"], url_path="cancel-rsvp")
    def cancel_rsvp(self, request: Request, pk: str | None = None) -> Response:
        """Cancel the caller's registration for the event.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response containing cancelled registration record.

        Raises:
            NotFound: If caller has no active registration.
        """
        user = cast(User, request.user)
        event = self.get_object()
        reg = Registration.objects.filter(event=event, user=user).first()
        if reg is None or (not reg.is_active and event.status != Event.Status.CANCELLED):
            raise NotFound("No active RSVP found for this event.")
        cancelled = cancel_registration(user, reg)
        return Response(RegistrationSerializer(cancelled, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="self-check-in", throttle_scope="checkin")
    def self_check_in_action(self, request: Request, pk: str | None = None) -> Response:
        """Self-check-in as an attendee using the event PIN.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response containing attendance record.
        """
        user = cast(User, request.user)
        event = self.get_object()
        pin = request.data.get("pin", "")
        attendance = self_check_in(user, event, pin)
        return Response(AttendanceSerializer(attendance, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="check-in", throttle_scope="checkin")
    def check_in(self, request: Request, pk: str | None = None) -> Response:
        """Perform attendee check-in using either PIN code or officer override.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response containing attendance record.

        Raises:
            ValidationError: If neither pin, registration_id, nor user_id is provided.
            NotFound: If specified registration cannot be found.
        """
        user = cast(User, request.user)
        event = self.get_object()
        pin = request.data.get("pin")
        if pin is not None:
            attendance = self_check_in(user, event, pin)
            return Response(AttendanceSerializer(attendance, context={"request": request}).data)

        reg_id = request.data.get("registration_id")
        user_id = request.data.get("user_id")
        if reg_id:
            reg = Registration.objects.filter(pk=reg_id, event=event).first()
        elif user_id:
            reg = Registration.objects.filter(
                user_id=user_id, event=event, status=Registration.Status.REGISTERED
            ).first()
        else:
            raise ValidationError("Either 'pin', 'registration_id', or 'user_id' is required.")
        if not reg:
            raise NotFound("Registration not found.")
        attendance = check_in_registration(user, reg)
        return Response(AttendanceSerializer(attendance, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="void-attendance")
    def void_attendance_action(self, request: Request, pk: str | None = None) -> Response:
        """Void the attendance of a registration (event managers only).

        Args:
            request: The incoming HTTP request; body carries registration_id.
            pk: Event primary key.

        Returns:
            Response containing the voided attendance record.
        """
        user = cast(User, request.user)
        attendance = self._attendance_for(self.get_object(), request)
        voided = void_attendance(user, attendance)
        return Response(AttendanceSerializer(voided, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="restore-attendance")
    def restore_attendance_action(self, request: Request, pk: str | None = None) -> Response:
        """Restore a voided attendance of a registration (event managers only).

        Args:
            request: The incoming HTTP request; body carries registration_id.
            pk: Event primary key.

        Returns:
            Response containing the restored attendance record.
        """
        user = cast(User, request.user)
        attendance = self._attendance_for(self.get_object(), request)
        restored = restore_attendance(user, attendance)
        return Response(AttendanceSerializer(restored, context={"request": request}).data)

    def _attendance_for(self, event: Event, request: Request) -> Attendance:
        """Look up the attendance of a registration that belongs to the event.

        Args:
            event: Event the registration must belong to.
            request: The incoming HTTP request; body carries registration_id.

        Returns:
            Matching Attendance record.

        Raises:
            NotFound: If no attendance exists for the registration.
        """
        registration_id = request.data.get("registration_id")
        attendance = None
        if registration_id:
            attendance = Attendance.objects.filter(
                registration_id=str(registration_id), registration__event=event
            ).first()
        if attendance is None:
            raise NotFound("Attendance not found.")
        return attendance

    @action(detail=True, methods=["post"], url_path="rotate-pin")
    def rotate_pin(self, request: Request, pk: str | None = None) -> Response:
        """Replace the event self-check-in PIN (event managers only).

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response containing event details with the new PIN.
        """
        user = cast(User, request.user)
        rotated = rotate_checkin_pin(user, self.get_object())
        return Response(
            EventDetailSerializer(self._reloaded(rotated), context={"request": request}).data
        )

    @action(detail=True, methods=["post"], url_path="associate-context")
    def associate_context(self, request: Request, pk: str | None = None) -> Response:
        """Associate the event with an active LTI course context.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response confirming association.

        Raises:
            ValidationError: If no active LTI context is bound to the request.
        """
        user = cast(User, request.user)
        event = self.get_object()
        context = getattr(request, "lti_context", None) or getattr(request, "launch_context", None)
        if not context:
            raise ValidationError("An active LTI context is required to associate.")
        grant = getattr(request, "launch_grant", None)
        session_key = getattr(grant, "session_key", None) or getattr(
            getattr(request, "session", None), "session_key", None
        )
        associate_event(
            user,
            context,
            event,
            launch_grant=grant,
            current_session_key=session_key,
        )
        return Response(
            {"detail": "Event associated with context.", "context_id": str(context.pk)},
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["get"])
    def registrations(self, request: Request, pk: str | None = None) -> Response:
        """List attendee registrations for the event (event managers only).

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response containing registrations list.
        """
        user = cast(User, request.user)
        event = self.get_object()
        _require_event_manager(user, event)
        regs = event.registrations.all().select_related("user")
        return Response(RegistrationSerializer(regs, many=True, context={"request": request}).data)

    @action(detail=True, methods=["get"])
    def attendances(self, request: Request, pk: str | None = None) -> Response:
        """List attendance records for the event (event managers only).

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response containing attendances list.
        """
        user = cast(User, request.user)
        event = self.get_object()
        _require_event_manager(user, event)
        attendances = (
            Attendance.objects.filter(registration__event=event)
            .select_related(
                "registration__event__organization", "registration__user", "checked_in_by"
            )
            .order_by("-checked_in_at")
        )
        return Response(
            AttendanceSerializer(attendances, many=True, context={"request": request}).data
        )
