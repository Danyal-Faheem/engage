from __future__ import annotations

from typing import Any

from django.db.models import Count, Q, QuerySet
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from engage.events.models import Attendance, Event, Registration
from engage.events.services import (
    _require_event_manager,
    associate_event,
    cancel_registration,
    check_in_registration,
    create_event,
    register_for_event,
    self_check_in,
    update_event,
    visible_events_for,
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
        memberships = (
            Membership.objects.filter(
                user=request.user,
                state__in=[Membership.State.ACTIVE, Membership.State.PENDING],
            )
            .select_related("organization")
            .order_by("organization__name")
        )
        registrations = (
            Registration.objects.filter(
                user=request.user,
                status=Registration.Status.REGISTERED,
            )
            .select_related("event__organization")
            .order_by("event__starts_at")
        )
        attendances = (
            Attendance.objects.filter(
                registration__user=request.user,
            )
            .select_related("registration__event__organization", "checked_in_by")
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
        context = getattr(self.request, "launch_context", None)
        return visible_organizations_for(self.request.user, context=context).annotate(
            active_member_count=Count(
                "memberships", filter=Q(memberships__state=Membership.State.ACTIVE)
            )
        )

    def get_serializer_class(self) -> type:
        if self.action == "list":
            return OrganizationListSerializer
        if self.action in ("create", "update", "partial_update"):
            return OrganizationWriteSerializer
        return OrganizationDetailSerializer

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        org = create_organization(
            actor=request.user,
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
        org = self.get_object()
        partial = kwargs.get("partial", False)
        serializer = self.get_serializer(org, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        updated = update_organization(request.user, org, **serializer.validated_data)
        return Response(OrganizationDetailSerializer(updated, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def join(self, request: Request, pk: str | None = None) -> Response:
        org = self.get_object()
        membership = request_membership(org, request.user)
        return Response(
            MembershipSerializer(membership, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"])
    def leave(self, request: Request, pk: str | None = None) -> Response:
        org = self.get_object()
        membership = Membership.objects.filter(
            organization=org,
            user=request.user,
            state__in=[Membership.State.ACTIVE, Membership.State.PENDING],
        ).first()
        if not membership:
            raise NotFound("No active or pending membership found in this organization.")
        left = leave_membership(request.user, membership)
        return Response(MembershipSerializer(left, context={"request": request}).data)

    @action(detail=True, methods=["get"])
    def members(self, request: Request, pk: str | None = None) -> Response:
        org = self.get_object()
        memberships = (
            Membership.objects.filter(organization=org, state=Membership.State.ACTIVE)
            .select_related("user")
            .order_by("user__display_name")
        )
        if _is_staff(request.user) or can_manage_organization(request.user, org):
            return Response(
                MembershipSerializer(memberships, many=True, context={"request": request}).data
            )
        return Response(
            PublicMemberSerializer(memberships, many=True, context={"request": request}).data
        )

    @action(detail=True, methods=["post"], url_path="associate-context")
    def associate_context(self, request: Request, pk: str | None = None) -> Response:
        org = self.get_object()
        context = getattr(request, "lti_context", None) or getattr(request, "launch_context", None)
        if not context:
            raise ValidationError("An active LTI context is required to associate.")
        grant = getattr(request, "launch_grant", None)
        session_key = getattr(grant, "session_key", None) or getattr(
            getattr(request, "session", None), "session_key", None
        )
        associate_organization(
            request.user,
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
        updated = appoint_officer(request.user, membership, title=title)
        return Response(MembershipSerializer(updated, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="remove-officer")
    def remove_officer(self, request: Request, pk: str | None = None) -> Response:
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
        updated = remove_officer_role(request.user, membership)
        return Response(MembershipSerializer(updated, context={"request": request}).data)


class MembershipViewSet(viewsets.ReadOnlyModelViewSet):
    """Inspect and manage individual memberships."""

    permission_classes = [IsAuthenticated]
    serializer_class = MembershipSerializer

    def get_queryset(self) -> QuerySet[Membership]:
        if getattr(self.request.user, "is_staff", False):
            return Membership.objects.all().select_related("organization", "user")
        return (
            Membership.objects.filter(user=self.request.user)
            .select_related("organization", "user")
            .order_by("organization__name")
        )

    @action(detail=True, methods=["post"])
    def leave(self, request: Request, pk: str | None = None) -> Response:
        membership = self.get_object()
        left = leave_membership(request.user, membership)
        return Response(MembershipSerializer(left, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="appoint-officer")
    def appoint_officer(self, request: Request, pk: str | None = None) -> Response:
        membership = self.get_object()
        title = request.data.get("officer_title", "")
        updated = appoint_officer(request.user, membership, title=title)
        return Response(MembershipSerializer(updated, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="remove-officer")
    def remove_officer(self, request: Request, pk: str | None = None) -> Response:
        membership = self.get_object()
        updated = remove_officer_role(request.user, membership)
        return Response(MembershipSerializer(updated, context={"request": request}).data)


class EventViewSet(viewsets.ModelViewSet):
    """List, retrieve, create, and manage campus events."""

    permission_classes = [IsAuthenticated]
    filterset_fields = ["category", "audience", "status", "organization"]
    search_fields = ["title", "description", "location"]
    ordering_fields = ["starts_at", "title"]
    ordering = ["starts_at"]
    throttle_scope = None

    def get_queryset(self) -> QuerySet[Event]:
        context = getattr(self.request, "launch_context", None)
        return (
            visible_events_for(self.request.user, context=context)
            .select_related("organization")
            .annotate(
                active_reg_count=Count(
                    "registrations",
                    filter=Q(registrations__status=Registration.Status.REGISTERED),
                )
            )
        )

    def get_serializer_class(self) -> type:
        if self.action == "list":
            return EventListSerializer
        if self.action in ("create", "update", "partial_update"):
            return EventWriteSerializer
        return EventDetailSerializer

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        event = create_event(
            actor=request.user,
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
            checkin_pin=data.get("checkin_pin", ""),
        )
        return Response(
            EventDetailSerializer(event, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )

    def update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        event = self.get_object()
        partial = kwargs.get("partial", False)
        serializer = self.get_serializer(event, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        changes = serializer.validated_data.copy()
        changes.pop("organization", None)
        updated = update_event(request.user, event, **changes)
        return Response(EventDetailSerializer(updated, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def rsvp(self, request: Request, pk: str | None = None) -> Response:
        event = self.get_object()
        reg = register_for_event(event, request.user)
        return Response(
            RegistrationSerializer(reg, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"], url_path="cancel-rsvp")
    def cancel_rsvp(self, request: Request, pk: str | None = None) -> Response:
        event = self.get_object()
        reg = Registration.objects.filter(
            event=event, user=request.user, status=Registration.Status.REGISTERED
        ).first()
        if not reg:
            raise NotFound("No active RSVP found for this event.")
        cancelled = cancel_registration(request.user, reg)
        return Response(RegistrationSerializer(cancelled, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="self-check-in", throttle_scope="checkin")
    def self_check_in_action(self, request: Request, pk: str | None = None) -> Response:
        event = self.get_object()
        pin = request.data.get("pin", "")
        attendance = self_check_in(request.user, event, pin)
        return Response(AttendanceSerializer(attendance, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="check-in", throttle_scope="checkin")
    def check_in(self, request: Request, pk: str | None = None) -> Response:
        event = self.get_object()
        pin = request.data.get("pin")
        if pin is not None:
            attendance = self_check_in(request.user, event, str(pin))
            return Response(AttendanceSerializer(attendance, context={"request": request}).data)

        # Officer check-in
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
        attendance = check_in_registration(request.user, reg)
        return Response(AttendanceSerializer(attendance, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="associate-context")
    def associate_context(self, request: Request, pk: str | None = None) -> Response:
        event = self.get_object()
        context = getattr(request, "lti_context", None) or getattr(request, "launch_context", None)
        if not context:
            raise ValidationError("An active LTI context is required to associate.")
        grant = getattr(request, "launch_grant", None)
        session_key = getattr(grant, "session_key", None) or getattr(
            getattr(request, "session", None), "session_key", None
        )
        associate_event(
            request.user,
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
        event = self.get_object()
        _require_event_manager(request.user, event)
        regs = event.registrations.all().select_related("user")
        return Response(RegistrationSerializer(regs, many=True, context={"request": request}).data)

    @action(detail=True, methods=["get"])
    def attendances(self, request: Request, pk: str | None = None) -> Response:
        event = self.get_object()
        _require_event_manager(request.user, event)
        attendances = (
            Attendance.objects.filter(registration__event=event)
            .select_related("registration__user", "checked_in_by")
            .order_by("-checked_in_at")
        )
        return Response(
            AttendanceSerializer(attendances, many=True, context={"request": request}).data
        )
