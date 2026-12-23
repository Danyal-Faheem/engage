"""REST API views and viewsets for campus accounts, organizations, and events."""

from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import logging
import secrets
import uuid
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import models, transaction
from django.db.models import (
    Count,
    Exists,
    F,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Subquery,
    Window,
)
from django.db.models.functions import RowNumber
from django.http import Http404, HttpResponse, StreamingHttpResponse
from django.middleware.csrf import get_token
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import mixins, status, viewsets
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import action
from rest_framework.exceptions import (
    APIException,
    MethodNotAllowed,
    NotFound,
    PermissionDenied,
    Throttled,
    ValidationError,
)
from rest_framework.generics import ListAPIView, get_object_or_404
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import AllowAny, BasePermission, IsAuthenticated
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import BaseThrottle, SimpleRateThrottle
from rest_framework.views import APIView

from engage.accounts.models import User
from engage.accounts.privacy import erase_own_account, export_user_data
from engage.api.throttling import (
    ContentReportThrottle,
    FailOpenScopedRateThrottle,
    FailOpenThrottleMixin,
)
from engage.audit.models import AuditEvent
from engage.audit.services import record
from engage.badges.services import active_awards_for
from engage.branding import resolve_theme
from engage.connectors.models import Course, ExternalUser
from engage.connectors.services import course_access_for, course_data_for
from engage.events.calendar import event_calendar, events_calendar
from engage.events.models import (
    Attendance,
    CalendarFeedToken,
    Event,
    EventHost,
    EventQuestion,
    EventSeries,
    Registration,
    RegistrationAnswer,
)
from engage.events.services import (
    SERIES_SCOPE_ALL,
    SERIES_SCOPE_FOLLOWING,
    SERIES_SCOPE_THIS,
    SERIES_SCOPES,
    _require_event_manager,
    active_calendar_feed_token,
    add_co_host,
    add_event_question,
    associate_event,
    can_manage_event,
    cancel_event,
    cancel_event_series,
    cancel_registration,
    check_in_registration,
    check_in_with_pass,
    claim_offer,
    clear_event_interest,
    create_event,
    create_event_series,
    current_checkin_display,
    delete_event_question,
    discovery_events,
    mark_event_interest,
    pass_for_registration,
    publish_event,
    publish_event_series,
    register_for_event,
    remove_co_host,
    restore_attendance,
    revealed_calendar_feed_token,
    review_event,
    revoke_calendar_feed_token,
    rotate_calendar_feed_token,
    rotate_checkin_pin,
    self_check_in,
    split_event_series,
    update_event,
    update_event_question,
    update_event_series_occurrence,
    update_event_series_template,
    visible_events_for,
    void_attendance,
    with_active_registration_count,
    with_viewer_state,
    withdraw_event,
)
from engage.feedback.services import (
    attended_events,
    feedback_status,
    feedback_summary,
    save_feedback,
)
from engage.health.checklist import (
    MANUAL_KEYS,
    acknowledge_item,
    checklist_status,
    unacknowledge_item,
)
from engage.health.services import (
    TooSoonError,
    latest_network_run,
    local_check_rows,
    queue_test_email,
    request_network_checks,
)
from engage.identity.models import LoginProvider
from engage.imports.files import MAX_UPLOAD_BYTES as IMPORT_MAX_BYTES
from engage.imports.kinds import KINDS
from engage.imports.matches import matches_of
from engage.imports.models import ImportBatch, ImportedSeat, ImportKind, ImportRow
from engage.imports.rows import import_fields
from engage.imports.services import (
    apply_batch,
    cancel_batch,
    create_batch,
    decide_seats,
    import_sources,
    is_import_staff,
    read_again,
    rows_with_remarks,
    set_mapping,
    waiting_rows,
)
from engage.integrations.models import ApiScope
from engage.lti.ags import can_create_lineitem_for_session, upsert_event_line_item_intent
from engage.lti.deep_linking import DeepLinkNotConfiguredError, sign_deep_linking_response
from engage.lti.models import DeepLinkSession, LaunchGrant, LTIRegistration
from engage.lti.services import _digest, grant_for_context, has_elevated_role, lms_course_url
from engage.lti.tool_keys import MissingToolKeyError
from engage.media.services import MAX_UPLOAD_BYTES, upload_media
from engage.moderation.models import ContentReport
from engage.moderation.services import (
    open_report_queue,
    report_content,
    resolve_content_reports,
)
from engage.notifications.models import Notification
from engage.notifications.push import push_enabled
from engage.notifications.services import (
    device_is_subscribed,
    inbox_rows_for,
    list_channel_preferences,
    local_start,
    mark_notifications_read,
    set_channel_preference,
    subscribe_device,
    unsubscribe_device,
)
from engage.organizations.models import (
    Announcement,
    Follow,
    Membership,
    OfficerPosition,
    Organization,
    OrganizationApplication,
    OrganizationRenewal,
    Term,
)
from engage.organizations.services import (
    ANNOUNCEMENT_FEED_LIMIT,
    _is_staff,
    add_application_founder,
    appoint_officer,
    approve_membership,
    archive_organization,
    associate_organization,
    build_involvement_record,
    can_manage_organization,
    can_start_club_application,
    confirm_application_founder,
    create_club_application,
    create_officer_position,
    create_organization,
    create_record_share,
    decline_membership,
    delete_officer_position,
    edit_announcement,
    follow_organization,
    is_active_officer,
    leave_membership,
    list_live_record_shares,
    list_officer_positions,
    live_record_share_for_token,
    managed_organizations_for,
    officer_organization_ids,
    post_announcement,
    reactivate_organization,
    recommended_organizations_for,
    remove_announcement,
    remove_member,
    remove_officer_role,
    renewal_status_for,
    request_membership,
    restore_membership,
    review_club_application,
    review_club_renewal,
    revoke_record_share,
    roster_is_visible_to,
    search_roster,
    submit_club_application,
    submit_club_renewal,
    unfollow_organization,
    update_club_application,
    update_officer_position,
    update_organization,
    visible_announcements_for,
    visible_applications_for,
    visible_organizations_for,
)
from engage.project.ratelimit import check_rate_limit, rate_limit_client_key
from engage.reports.services import (
    CAMPUS_CSV_TABLES,
    ORGANIZATION_CSV_TABLES,
    ReportWindow,
    campus_csv_table,
    campus_report,
    course_attendance_summary,
    organization_csv_table,
    organization_report,
    report_window,
)
from engage.search import SEARCH_RANK, text_search

from .authentication import (
    ApiTokenAuthentication,
    ApiTokenReadMixin,
    DeepLinkTokenAuthentication,
)
from .serializers import (
    SERIES_OCCURRENCE_FIELDS,
    SERIES_SCHEDULE_FIELDS,
    SERIES_TEMPLATE_API_FIELDS,
    AnnouncementEditSerializer,
    AnnouncementSerializer,
    AnnouncementWriteSerializer,
    AttendanceSerializer,
    AttendeePassSerializer,
    AuditEventSerializer,
    AuthMeSerializer,
    CalendarTokenResponseSerializer,
    CampusReportSerializer,
    CheckInDisplaySerializer,
    ClubApplicationFounderAddSerializer,
    ClubApplicationReviewSerializer,
    ClubApplicationSerializer,
    ClubApplicationWriteSerializer,
    ClubRenewalReviewSerializer,
    ClubRenewalSerializer,
    ClubRenewalStatusSerializer,
    ClubRenewalSubmitSerializer,
    ContentReportCreateSerializer,
    ContentReportQueueItemSerializer,
    ContentReportResolvedSerializer,
    ContentReportResolveSerializer,
    ContentReportSerializer,
    CourseAttendanceSummarySerializer,
    CourseDataCourseSerializer,
    DeepLinkCandidateSerializer,
    DeepLinkRespondRequestSerializer,
    DeepLinkRespondResponseSerializer,
    DeepLinkSessionSerializer,
    EventCoHostRequestSerializer,
    EventCreateSerializer,
    EventDetailSerializer,
    EventFeedbackStateSerializer,
    EventFeedbackSummarySerializer,
    EventFeedbackWriteSerializer,
    EventListSerializer,
    EventQuestionSerializer,
    EventQuestionWriteSerializer,
    EventReviewQueueSerializer,
    EventReviewRequestSerializer,
    EventRsvpRequestSerializer,
    EventSeriesDetailSerializer,
    EventSeriesOccurrenceSerializer,
    EventSeriesScheduleSerializer,
    EventSeriesTemplateSerializer,
    EventSeriesWriteSerializer,
    EventWriteSerializer,
    FollowStateSerializer,
    ImportApplySerializer,
    ImportBatchCreateSerializer,
    ImportBatchSerializer,
    ImportChoicesSerializer,
    ImportedSeatSerializer,
    ImportMappingSerializer,
    ImportRowSerializer,
    ImportSeatDecisionSerializer,
    InterestStateSerializer,
    InvolvementRecordSerializer,
    MediaAssetSerializer,
    MediaUploadRequestSerializer,
    MembershipSerializer,
    MyBadgeSerializer,
    MyInvolvementSerializer,
    NotificationPreferencesResponseSerializer,
    NotificationPreferenceUpdateSerializer,
    NotificationReadSerializer,
    NotificationSerializer,
    OfficerAppointSerializer,
    OfficerPositionEditSerializer,
    OfficerPositionSerializer,
    OfficerPositionWriteSerializer,
    OrganizationDetailSerializer,
    OrganizationListSerializer,
    OrganizationReportSerializer,
    OrganizationUpdateSerializer,
    OrganizationWriteSerializer,
    PublicEventSerializer,
    PublicInvolvementRecordSerializer,
    PublicMemberSerializer,
    PublicOrganizationSerializer,
    PushCheckSerializer,
    PushConfigSerializer,
    PushStatusSerializer,
    PushSubscriptionSerializer,
    PushUnsubscribeSerializer,
    RecommendationSerializer,
    RecordShareCreatedSerializer,
    RecordShareCreateSerializer,
    RecordShareSerializer,
    RegistrationSerializer,
    RosterRegistrationSerializer,
    SetupAcknowledgeSerializer,
    SetupHealthSerializer,
    SetupNetworkRunSerializer,
    TermSerializer,
    ThemeSerializer,
    UserAccountDeleteRequestSerializer,
    UserAccountDeleteResponseSerializer,
    UserMeSerializer,
    UserPreferencesSerializer,
)

logger = logging.getLogger(__name__)


class CalendarRenderer(BaseRenderer):
    """DRF renderer for RFC 5545 iCalendar (``text/calendar``) responses."""

    media_type = "text/calendar"
    format = "ics"
    charset = "utf-8"

    def render(
        self,
        data: Any,
        accepted_media_type: str | None = None,
        renderer_context: Mapping[str, Any] | None = None,
    ) -> bytes:
        """Encode iCalendar payloads or fallback error bodies as UTF-8 bytes.

        Args:
            data: Response payload (bytes, str, or mapping).
            accepted_media_type: Negotiated media type, if any.
            renderer_context: Optional DRF renderer context.

        Returns:
            UTF-8 encoded bytes for the response body.
        """
        if data is None:
            return b""
        if isinstance(data, bytes):
            return data
        if isinstance(data, str):
            return data.encode(self.charset)
        if isinstance(data, Mapping) and "detail" in data:
            return str(data["detail"]).encode(self.charset)
        return json.dumps(data).encode(self.charset)


class SchemaAccessPermission(BasePermission):
    """Grant schema access in DEBUG mode or to authenticated staff users."""

    def has_permission(self, request: Request, view: Any) -> bool:
        """Check whether caller is allowed to access the OpenAPI schema or documentation.

        Args:
            request: The incoming HTTP request.
            view: The view being accessed.

        Returns:
            True if settings.DEBUG is enabled or user is authenticated staff; False otherwise.
        """
        if getattr(settings, "DEBUG", False):
            return True
        user = getattr(request, "user", None)
        return bool(user and user.is_authenticated and user.is_staff)


def _visible_course_spaces(user: User, context_ids: list[str]) -> dict[str, dict[str, str]]:
    """Map each launch context to its course's space when the viewer can see that space.

    Args:
        user: Viewer whose visibility decides which spaces are named.
        context_ids: Primary keys of the session's launch contexts, as strings.

    Returns:
        Context id to {id, slug, name} of the course space. Contexts without a visible space
        are absent. Two queries at most, whatever the number of contexts.
    """
    if not context_ids:
        return {}
    spaces: dict[str, Organization] = {}
    for course in Course.objects.filter(
        lti_context_id__in=context_ids, space__isnull=False
    ).select_related("space"):
        if course.space is not None and course.lti_context_id is not None:
            spaces[str(course.lti_context_id)] = course.space
    visible = set(
        visible_organizations_for(user)
        .filter(pk__in=[space.pk for space in spaces.values()])
        .values_list("pk", flat=True)
    )
    return {
        context_id: {"id": str(space.pk), "slug": space.slug, "name": space.name}
        for context_id, space in spaces.items()
        if space.pk in visible
    }


@method_decorator(ensure_csrf_cookie, name="dispatch")
class AuthMeView(APIView):
    """Return currently authenticated user and active launch context."""

    permission_classes = [IsAuthenticated]
    serializer_class = AuthMeSerializer

    @extend_schema(responses=AuthMeSerializer)
    def get(self, request: Request) -> Response:
        """Retrieve profile data and all active LTI launch contexts for current session.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response containing user profile, contexts list, and legacy context fields.
        """
        user = cast(User, request.user)
        data = UserMeSerializer(user).data

        contexts_data: list[dict[str, Any]] = []
        launched_at: dict[uuid.UUID, datetime] = {}
        session = getattr(request, "session", None)
        if session and session.session_key:
            session_digest = _digest(session.session_key)
            now = timezone.now()
            grants = (
                LaunchGrant.objects.filter(
                    session_key=session_digest,
                    user=user,
                    revoked_at__isnull=True,
                    expires_at__gt=now,
                    context__isnull=False,
                    registration__enabled=True,
                )
                .select_related("context", "registration__login_provider")
                .order_by("-issued_at", "-pk")
            )
            for grant in grants:
                if not grant.context or grant.context.pk in launched_at:
                    continue
                launched_at[grant.context.pk] = grant.issued_at
                elevated_until = (
                    grant.elevated_role_expires_at.isoformat()
                    if grant.elevated_role_expires_at and grant.elevated_role_expires_at > now
                    else None
                )
                return_url = grant.return_url or lms_course_url(
                    grant.registration, grant.context.context_id
                )
                contexts_data.append(
                    {
                        "id": str(grant.context.pk),
                        "title": grant.context.title,
                        "label": grant.context.label,
                        "elevated_until": elevated_until,
                        "return_url": return_url or None,
                    }
                )

        spaces = _visible_course_spaces(user, [str(c["id"]) for c in contexts_data])
        course_access = course_access_for(user, launched_at)
        for context in contexts_data:
            context["course_space"] = spaces.get(str(context["id"]))
            context["course_access"] = course_access.get(uuid.UUID(context["id"]))
        data["contexts"] = contexts_data
        data["can_start_club"] = can_start_club_application(user)
        data["manages_organizations"] = [
            {"id": str(org.pk), "slug": org.slug, "name": org.name}
            for org in managed_organizations_for(user)
        ]
        if contexts_data:
            data["context_id"] = contexts_data[0]["id"]
            data["context_title"] = contexts_data[0]["title"]
        else:
            data["context_id"] = None
            data["context_title"] = None
        return Response(data)


class MyInvolvementView(APIView):
    """Return current user's memberships, registered events, and attendances."""

    permission_classes = [IsAuthenticated]
    serializer_class = MyInvolvementSerializer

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
            .select_related("organization__logo", "organization__cover", "user", "term")
            .order_by("organization__name")
        )
        registrations = (
            Registration.objects.filter(
                user=user,
                status=Registration.Status.REGISTERED,
            )
            .select_related("event__organization__logo", "event__organization__cover", "user")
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


def _calendar_link_body(raw_token: str | None, *, active: bool) -> dict[str, Any]:
    """Build the calendar link state returned to the owner.

    Args:
        raw_token: The raw bearer token, or None when it cannot be shown.
        active: Whether the user has an active feed link.

    Returns:
        Mapping with ``active``, ``token`` and the ``feed_path`` that carries the token.
    """
    feed_path = f"/api/v1/me/calendar.ics?token={raw_token}" if raw_token is not None else None
    return {"active": active, "token": raw_token, "feed_path": feed_path}


def _limit_action(request: Request, view: Any, scope: str) -> None:
    """Count this request against a rate limit scope, and refuse it once the budget is spent.

    For a view or action that also serves reads. DRF applies ``view.throttle_scope`` to every
    method, so the handler calls this itself for the requests that count. Only the scoped throttle
    runs, so the global per-user budget is not used twice.

    Args:
        request: The incoming HTTP request.
        view: The view answering it.
        scope: A key of ``DEFAULT_THROTTLE_RATES``.

    Raises:
        Throttled: When the caller has used up the budget.
    """
    view.throttle_scope = scope
    throttle = FailOpenScopedRateThrottle()
    if not throttle.allow_request(request, view):
        view.throttled(request, throttle.wait() or 0.0)


class CalendarTokenView(APIView):
    """Show, create and rotate the user's external calendar subscription feed link."""

    permission_classes = [IsAuthenticated]
    serializer_class = CalendarTokenResponseSerializer

    @extend_schema(responses={status.HTTP_200_OK: CalendarTokenResponseSerializer})
    def get(self, request: Request) -> Response:
        """Return the active feed link, with its URL when it can be shown again.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response with the link state. The body holds a bearer credential, so it is not cached.
        """
        user = cast(User, request.user)
        feed_token = active_calendar_feed_token(user)
        if feed_token is None:
            body = _calendar_link_body(None, active=False)
        else:
            body = _calendar_link_body(revealed_calendar_feed_token(feed_token), active=True)
        response = Response(body, status=status.HTTP_200_OK)
        response["Cache-Control"] = "private, no-cache, no-store, must-revalidate"
        return response

    @extend_schema(
        request=None,
        responses={status.HTTP_200_OK: CalendarTokenResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        """Revoke active tokens and issue a fresh 32-byte feed bearer token.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response containing the new raw token and feed path.
        """
        _limit_action(request, self, "calendar_token")
        user = cast(User, request.user)
        raw_token, _ = rotate_calendar_feed_token(user)
        return Response(_calendar_link_body(raw_token, active=True), status=status.HTTP_200_OK)


class CalendarTokenRevokeView(APIView):
    """Turn off the user's calendar feed link without issuing a new one.

    It has no hourly limit, so that a leaked link can always be turned off.
    """

    permission_classes = [IsAuthenticated]

    @extend_schema(
        request=None,
        responses={status.HTTP_200_OK: CalendarTokenResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        """Revoke the active feed token, so its URL returns 401.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response with the link state, which is now inactive.
        """
        revoke_calendar_feed_token(cast(User, request.user))
        return Response(_calendar_link_body(None, active=False), status=status.HTTP_200_OK)


class CalendarFeedTokenThrottle(FailOpenThrottleMixin, SimpleRateThrottle):
    """Throttle external calendar feed requests per token hash.

    ``UserCalendarFeedView`` runs it only for a token it knows, so a made-up token never gets a
    budget, or a cache row, of its own.

    Fails open when the cache is unavailable (see ``FailOpenThrottleMixin``).
    """

    scope = "calendar_feed"

    def get_rate(self) -> str | None:
        """Read ``ENGAGE_THROTTLE_CALENDAR_FEED`` per request, or DRF's rate when blank."""
        configured = str(getattr(settings, "ENGAGE_THROTTLE_CALENDAR_FEED", "") or "")
        return configured or super().get_rate()

    def get_cache_key(self, request: Request, view: Any) -> str | None:
        """Build a stable cache key from the SHA-256 of ``?token=``."""
        raw_token = request.query_params.get("token", "")
        ident = f"token:{hashlib.sha256(raw_token.encode('utf-8')).hexdigest()}"
        return self.cache_format % {"scope": self.scope, "ident": ident}


class PublicCalendarFeedThrottle(CalendarFeedTokenThrottle):
    """Throttle the public calendar feeds per client IP, whatever the query string says.

    A ``token`` parameter does not change the bucket, so the feeds cannot be spread across buckets
    by varying it. The budget is ``ENGAGE_THROTTLE_CALENDAR_FEED``.
    """

    def get_cache_key(self, request: Request, view: Any) -> str | None:
        """Build the cache key from the client IP only.

        Args:
            request: The incoming HTTP request.
            view: The view being throttled.

        Returns:
            The cache key for this client's bucket.
        """
        ident = f"ip:{self.get_ident(request)}"
        return self.cache_format % {"scope": self.scope, "ident": ident}


def _count_bad_link(view: APIView, request: Request, scope: str) -> None:
    """Count one request with a bad link token against its client address.

    Requests with a working link never count here and are never refused for it. So nobody can stop
    the other links behind a shared campus address by sending bad ones.

    Args:
        view: The view that refuses the token.
        request: The incoming HTTP request.
        scope: Which kind of link was bad. Each kind has a budget of its own.

    Raises:
        Throttled: When this address has used up its budget for bad links.
    """
    allowed, retry_after = check_rate_limit(
        scope,
        rate_limit_client_key(request._request),
        settings.ENGAGE_THROTTLE_CALENDAR_FEED_ADDRESS,
    )
    if not allowed:
        view.throttled(request, retry_after)


class MyRecordView(APIView):
    """Return the signed-in student's own involvement record, grouped by term."""

    permission_classes = [IsAuthenticated]
    serializer_class = InvolvementRecordSerializer

    @extend_schema(responses={status.HTTP_200_OK: InvolvementRecordSerializer})
    def get(self, request: Request) -> Response:
        """Return the record. It is private, so it is never cached.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response with the record.
        """
        user = cast(User, request.user)
        response = Response(
            InvolvementRecordSerializer(build_involvement_record(user)).data,
            status=status.HTTP_200_OK,
        )
        response["Cache-Control"] = "private, no-cache, no-store, must-revalidate"
        return response


class MyBadgesView(APIView):
    """List the signed-in student's badges that have not been revoked, oldest first."""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses={status.HTTP_200_OK: MyBadgeSerializer(many=True)})
    def get(self, request: Request) -> Response:
        """Return the live awards. Revoked awards are never listed.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response with the badges, each with its name, description, image URL, issuer and date.
        """
        user = cast(User, request.user)
        response = Response(
            MyBadgeSerializer(active_awards_for(user), many=True).data,
            status=status.HTTP_200_OK,
        )
        response["Cache-Control"] = "private, no-cache, no-store, must-revalidate"
        return response


class MyRecordSharesView(APIView):
    """List the student's live record links, or create a new one."""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses={status.HTTP_200_OK: RecordShareSerializer(many=True)})
    def get(self, request: Request) -> Response:
        """Return the live links. The tokens are not included.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response with the live links, newest first.
        """
        user = cast(User, request.user)
        response = Response(
            RecordShareSerializer(list_live_record_shares(user), many=True).data,
            status=status.HTTP_200_OK,
        )
        response["Cache-Control"] = "private, no-cache, no-store, must-revalidate"
        return response

    @extend_schema(
        request=RecordShareCreateSerializer,
        responses={status.HTTP_201_CREATED: RecordShareCreatedSerializer},
    )
    def post(self, request: Request) -> Response:
        """Create a link. Its token appears in the response once and is never stored raw.

        Args:
            request: The incoming HTTP request, with ``expires_in_days`` and, optionally,
                ``include_unlisted``.

        Returns:
            Response with the new link's id, its dates and its path, ``/record/<token>``.
        """
        body = RecordShareCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        user = cast(User, request.user)
        raw_token, share = create_record_share(
            user,
            expires_in_days=body.validated_data["expires_in_days"],
            include_unlisted=body.validated_data["include_unlisted"],
        )
        created = RecordShareCreatedSerializer(
            {
                "id": share.pk,
                "created_on": share.created_on,
                "expires_on": share.expires_on,
                "include_unlisted": share.include_unlisted,
                "path": f"/record/{raw_token}",
            }
        ).data
        response = Response(created, status=status.HTTP_201_CREATED)
        response["Cache-Control"] = "no-store"
        return response


class MyRecordShareRevokeView(APIView):
    """Turn off one of the student's record links."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses={status.HTTP_204_NO_CONTENT: None})
    def post(self, request: Request, pk: uuid.UUID) -> Response:
        """Revoke a link. Revoking a link twice is harmless.

        Args:
            request: The incoming HTTP request.
            pk: The link's id.

        Returns:
            Empty 204 response.

        Raises:
            NotFound: If the link does not exist or belongs to another student.
        """
        if not revoke_record_share(cast(User, request.user), pk):
            raise NotFound("This link was not found.")
        return Response(status=status.HTTP_204_NO_CONTENT)


class PublicRecordThrottle(CalendarFeedTokenThrottle):
    """Throttle each working record link, whoever opens it.

    The rate is ``ENGAGE_THROTTLE_CALENDAR_FEED``, as for calendar links. ``PublicRecordView`` runs
    it only for a live link, so a made-up token never gets a budget, or a cache row, of its own.
    """

    scope = "public_record"

    def get_cache_key(self, request: Request, view: Any) -> str | None:
        """Build the cache key from the SHA-256 of the token in the link's path.

        Args:
            request: The incoming HTTP request.
            view: The view being throttled, whose ``token`` comes from the URL.

        Returns:
            The cache key for this link's bucket.
        """
        ident = f"token:{hashlib.sha256(view.kwargs['token'].encode('utf-8')).hexdigest()}"
        return self.cache_format % {"scope": self.scope, "ident": ident}


class PublicRecordView(APIView):
    """Read-only record for anyone holding a live share link. No sign-in is needed."""

    # The link is the only credential, so no session is read and no CSRF check applies.
    authentication_classes = []
    permission_classes = [AllowAny]
    # ``get`` applies the limits, because which one counts depends on whether the link is live.
    throttle_classes = []

    @extend_schema(
        auth=[],
        responses={
            status.HTTP_200_OK: PublicInvolvementRecordSerializer,
            status.HTTP_404_NOT_FOUND: None,
        },
    )
    def get(self, request: Request, token: str) -> Response:
        """Return the shared record. Unknown, expired, revoked and closed links all get one 404.

        Club visibility and event audience are read now, not when the link was made. The answer
        never says that something was left out.

        Args:
            request: The incoming HTTP request.
            token: The raw token from the link.

        Returns:
            The record with the day the link stops working, or a 404.

        Raises:
            Throttled: When this link, or this address's budget for bad links, is used up.
        """
        share = live_record_share_for_token(token)
        if share is None:
            _count_bad_link(self, request, "public_record_address")
            response = Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
        else:
            throttle = PublicRecordThrottle()
            if not throttle.allow_request(request, self):
                self.throttled(request, throttle.wait() or 0.0)
            record_data = build_involvement_record(
                share.user, include_unlisted=share.include_unlisted
            )
            body = PublicInvolvementRecordSerializer(
                {
                    "display_name": record_data["display_name"],
                    "badges": record_data["badges"],
                    "terms": record_data["terms"],
                    "imported": record_data["imported"],
                    "expires_on": share.expires_on,
                }
            ).data
            response = Response(body, status=status.HTTP_200_OK)
        response["Cache-Control"] = "no-store"
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response


class UserCalendarFeedView(APIView):
    """Serve external iCalendar (.ics) feed for a user's registered events."""

    # Calendar clients send no session; the per-user feed token is the only credential.
    authentication_classes = []
    permission_classes = [AllowAny]
    # ``get`` applies the limits, because which one counts depends on whether the token is known.
    throttle_classes = []
    renderer_classes = [CalendarRenderer, JSONRenderer]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="token",
                type=str,
                location=OpenApiParameter.QUERY,
                required=True,
                description="User calendar feed token",
            )
        ],
        responses={(200, "text/calendar"): bytes},
    )
    def get(self, request: Request) -> HttpResponse | Response:
        """Authenticate via bearer token and return user's iCalendar feed.

        Args:
            request: The incoming HTTP request.

        Returns:
            HttpResponse with text/calendar content type or 401 error response.

        Raises:
            Throttled: When this link, or this address's budget for bad links, is used up.
        """
        raw_token = request.query_params.get("token")
        if not raw_token:
            return self._refuse_token(request, "Missing calendar feed token.")

        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        feed_token = (
            CalendarFeedToken.objects.filter(token_hash=token_hash).select_related("user").first()
        )
        if (
            feed_token is None
            or not feed_token.is_active
            or not secrets.compare_digest(feed_token.token_hash, token_hash)
        ):
            return self._refuse_token(request, "Invalid or revoked calendar feed token.")

        throttle = CalendarFeedTokenThrottle()
        if not throttle.allow_request(request, self):
            self.throttled(request, throttle.wait() or 0.0)
        user = feed_token.user
        if not user.is_active:
            return Response(
                {"detail": "User account is inactive."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        confirmed_registered = Q(
            status=Event.Status.PUBLISHED,
            registrations__user=user,
            registrations__status=Registration.Status.REGISTERED,
        )
        cancelled_registered = Q(
            status=Event.Status.CANCELLED,
            registrations__user=user,
            registrations__cancelled_at=models.F("cancelled_at"),
        )
        events = (
            Event.objects.filter(confirmed_registered | cancelled_registered)
            .select_related("organization__logo", "organization__cover")
            .distinct()
            .order_by("starts_at")
        )

        feed_bytes = events_calendar(events)
        response = HttpResponse(feed_bytes, content_type="text/calendar; charset=utf-8")
        response["Cache-Control"] = "private, no-cache, no-store, must-revalidate"
        return response

    def _refuse_token(self, request: Request, detail: str) -> Response:
        """Answer 401 for a missing, unknown or revoked token, counted per client address.

        Args:
            request: The incoming HTTP request.
            detail: Why the token was refused.

        Returns:
            The 401 response.

        Raises:
            Throttled: When this address has used up its budget for bad links.
        """
        _count_bad_link(self, request, "calendar_feed_address")
        return Response({"detail": detail}, status=status.HTTP_401_UNAUTHORIZED)


def _require_public_calendar() -> None:
    """Refuse public calendar feeds unless the institution has turned them on.

    Raises:
        NotFound: When ENGAGE_PUBLIC_CALENDAR is off.
    """
    if not getattr(settings, "ENGAGE_PUBLIC_CALENDAR", False):
        raise NotFound()


def _upcoming_public_events() -> QuerySet[Event]:
    """Return the events an anonymous visitor may see that have not ended, soonest first.

    Anonymous visibility already means published, campus audience, listed club, active organization.

    Returns:
        Events for a public calendar feed.
    """
    return (
        visible_events_for(AnonymousUser())
        .filter(ends_at__gte=timezone.now())
        .order_by("starts_at")
    )


def _public_club(ref: str) -> Organization | None:
    """Find a listed, active club by its slug or id, as an anonymous visitor sees it.

    Args:
        ref: The slug, or a UUID for the club's id.

    Returns:
        The club, or None when it is missing, unlisted, archived or a course space.
    """
    lookup = Q(slug=ref)
    try:
        lookup |= Q(pk=uuid.UUID(ref))
    except ValueError:
        pass
    return (
        visible_organizations_for(AnonymousUser())
        .filter(lookup, kind=Organization.Kind.CLUB)
        .first()
    )


def _public_calendar_response(events: QuerySet[Event], calendar_name: str) -> HttpResponse:
    """Serialize public events as an iCalendar response with a short shared cache lifetime.

    Args:
        events: Events already limited to what the feed may show.
        calendar_name: Calendar name that calendar apps display.

    Returns:
        HttpResponse with the .ics body.
    """
    response = HttpResponse(
        events_calendar(events, calendar_name=calendar_name),
        content_type="text/calendar; charset=utf-8",
    )
    response["Cache-Control"] = "public, max-age=300"
    return response


class CampusCalendarFeedView(APIView):
    """Serve the campus-wide public events as an iCalendar feed, when public feeds are on."""

    # No session and no token: anyone with the URL can subscribe, so only public events appear.
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [PublicCalendarFeedThrottle]
    renderer_classes = [CalendarRenderer, JSONRenderer]

    @extend_schema(responses={(200, "text/calendar"): bytes})
    def get(self, request: Request) -> HttpResponse:
        """Return upcoming campus events as iCalendar, or 404 when public feeds are off.

        Args:
            request: The incoming HTTP request.

        Returns:
            HttpResponse with text/calendar content and a five-minute public cache lifetime.

        Raises:
            NotFound: When ENGAGE_PUBLIC_CALENDAR is off.
        """
        _require_public_calendar()
        return _public_calendar_response(_upcoming_public_events(), "Engage campus events")


class ClubCalendarFeedView(APIView):
    """Serve one listed club's public events as an iCalendar feed, when public feeds are on."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [PublicCalendarFeedThrottle]
    renderer_classes = [CalendarRenderer, JSONRenderer]

    @extend_schema(responses={(200, "text/calendar"): bytes})
    def get(self, request: Request, ref: str) -> HttpResponse:
        """Return one club's upcoming public events as iCalendar.

        Args:
            request: The incoming HTTP request.
            ref: The club's slug, or its id.

        Returns:
            HttpResponse with text/calendar content and a five-minute public cache lifetime.

        Raises:
            NotFound: When public feeds are off, or no listed club matches ``ref``.
        """
        _require_public_calendar()
        organization = _public_club(ref)
        if organization is None:
            raise NotFound()
        events = _upcoming_public_events().filter(organization=organization)
        return _public_calendar_response(events, f"{organization.name} events")


class _Echo:
    """An object that implements just the write method of the file-like interface."""

    def write(self, value: str) -> str:
        """Return the written string directly.

        Args:
            value: Text chunk to stream.

        Returns:
            The input value unmodified.
        """
        return value


def _sanitize_csv_cell(value: Any) -> str:
    """Prefix formula injection trigger characters with a single quote.

    Args:
        value: Any cell content to sanitize.

    Returns:
        String with formula trigger characters safely escaped.
    """
    if value is None:
        return ""
    text = str(value)
    stripped = text.lstrip()
    if (stripped and stripped[0] in ("=", "+", "-", "@", "\t", "\r")) or (
        text and text[0] in ("\t", "\r")
    ):
        return f"'{text}"
    return text


def _answer_text(value: Any) -> str:
    """Render one stored answer as the text a spreadsheet cell shows.

    Args:
        value: The stored answer, or None when the attendee gave none.

    Returns:
        "Yes" or "No" for a tick box, choices joined with "; ", and the text otherwise.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, list):
        return "; ".join(str(item) for item in value)
    return str(value)


class EventAttendanceCsvView(APIView):
    """Streaming CSV export of event attendance records."""

    permission_classes = [IsAuthenticated]
    throttle_scope = "export"

    @extend_schema(
        responses={(200, "text/csv"): bytes},
    )
    def get(
        self, request: Request, pk: str | None = None, id: str | None = None
    ) -> HttpResponse | StreamingHttpResponse | Response:
        """Stream attendance roster in CSV format for authorized managers.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key from URL pattern.
            id: Optional alternative event primary key.

        Returns:
            StreamingHttpResponse containing attendance CSV data.

        Raises:
            NotFound: If the event does not exist.
            PermissionDenied: If caller is not authorized to manage the event's organization.
        """
        event_id = pk or id
        event = get_object_or_404(
            Event.objects.select_related(
                "organization",
                "organization__course__connector",
                "organization__course_group__course__connector",
                "organization__site_group__connector",
                "organization__program",
            ),
            pk=event_id,
        )
        user = cast(User, request.user)
        if not can_manage_event(user, event):
            raise PermissionDenied(
                "You do not have permission to export attendance for this event."
            )

        is_course_space = event.organization.kind == Organization.Kind.COURSE_SPACE
        record(
            "attendance.exported",
            event,
            actor=user,
            organization=event.organization,
            changes={
                "event_title": event.title,
                "is_course_space": is_course_space,
            },
        )
        registrations: QuerySet[Any]

        if is_course_space:
            columns = [
                "display_name",
                "lms_username",
                "registration_status",
                "checked_in_at",
                "voided",
            ]
            ext_user_qs = ExternalUser.objects.filter(user=OuterRef("user_id"))
            course = getattr(event.organization, "course", None)
            course_group = getattr(event.organization, "course_group", None)
            site_group = getattr(event.organization, "site_group", None)
            program = getattr(event.organization, "program", None)
            if course is not None:
                ext_user_qs = ext_user_qs.filter(connector=course.connector)
            elif course_group is not None:
                ext_user_qs = ext_user_qs.filter(connector=course_group.course.connector)
            elif site_group is not None:
                ext_user_qs = ext_user_qs.filter(connector=site_group.connector)
            elif program is not None:
                ext_user_qs = ext_user_qs.filter(connector__courses__programs=program).distinct()
            lms_username_subquery = Subquery(ext_user_qs.values("username")[:1])
            registrations = (
                event.registrations.select_related("user", "attendance")
                .annotate(lms_username=lms_username_subquery)
                .order_by("registered_at", "id")
            )
        else:
            # An import never puts anyone in a course space, so only this file names the source.
            columns = ["display_name", "registration_status", "checked_in_at", "voided", "source"]
            registrations = event.registrations.select_related("user", "attendance").order_by(
                "registered_at", "id"
            )

        # One column per RSVP question, headed by its label. Answers load in one query, keyed by
        # (registration, question), so the roster stays at a fixed number of queries.
        questions = list(event.questions.all())
        answers: dict[tuple[uuid.UUID, uuid.UUID], Any] = {}
        if questions:
            answers = {
                (registration_id, question_id): value
                for registration_id, question_id, value in RegistrationAnswer.objects.filter(
                    registration__event=event
                ).values_list("registration_id", "question_id", "value")
            }
        columns = [*columns, *(_sanitize_csv_cell(question.label) for question in questions)]

        try:
            tz = ZoneInfo(event.timezone)
        except Exception:
            tz = ZoneInfo("UTC")

        def generate_csv() -> Iterator[str]:
            echo = _Echo()
            writer = csv.writer(echo)
            yield writer.writerow(columns)
            for reg in registrations.iterator():
                u = reg.user
                is_erased = u.deleted_at is not None
                disp_name = "Former member" if is_erased else (u.display_name or str(u.id))
                att = getattr(reg, "attendance", None)
                if att and att.checked_in_at:
                    checked_in_str = att.checked_in_at.astimezone(tz).isoformat()
                else:
                    checked_in_str = ""
                voided_str = "true" if (att and att.voided_at is not None) else "false"

                if is_course_space:
                    lms_uname = "" if is_erased else (getattr(reg, "lms_username", "") or "")
                    row = [
                        _sanitize_csv_cell(disp_name),
                        _sanitize_csv_cell(lms_uname),
                        _sanitize_csv_cell(reg.status),
                        _sanitize_csv_cell(checked_in_str),
                        _sanitize_csv_cell(voided_str),
                    ]
                else:
                    row = [
                        _sanitize_csv_cell(disp_name),
                        _sanitize_csv_cell(reg.status),
                        _sanitize_csv_cell(checked_in_str),
                        _sanitize_csv_cell(voided_str),
                        _sanitize_csv_cell(att.source if att else ""),
                    ]
                row.extend(
                    _sanitize_csv_cell(_answer_text(answers.get((reg.pk, question.pk))))
                    for question in questions
                )
                yield writer.writerow(row)

        response = StreamingHttpResponse(generate_csv(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="attendance-{event.id}.csv"'
        return response


class CourseAttendanceSummaryView(APIView):
    """Return attendance summary counts for events in a course space."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses={status.HTTP_200_OK: CourseAttendanceSummarySerializer(many=True)},
    )
    def get(self, request: Request, id: str | None = None, pk: str | None = None) -> Response:
        """Retrieve registered and attended counts for the published events in the course space.

        Args:
            request: The incoming HTTP request.
            id: Course primary key from URL pattern.
            pk: Optional alternative primary key.

        Returns:
            Response containing event attendance summaries.

        Raises:
            NotFound: If the course does not exist.
            PermissionDenied: If caller cannot manage the course space.
        """
        course_id = id or pk
        course = get_object_or_404(Course.objects.select_related("space"), pk=course_id)
        user = cast(User, request.user)
        if not user.is_staff:
            if not course.space or not can_manage_organization(user, course.space):
                raise PermissionDenied(
                    "You do not have permission to view attendance summary for this course."
                )

        events = course_attendance_summary(course)
        serializer = CourseAttendanceSummarySerializer(events, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class ReportCsvRenderer(BaseRenderer):
    """Write a report table as CSV. Every cell goes through the same formula escaping as rosters.

    The renderer also handles error bodies, which have no table: those come out as a one-cell
    ``detail`` table so that a refused request still reads as text.
    """

    media_type = "text/csv"
    format = "csv"
    charset = "utf-8"

    def render(
        self,
        data: Any,
        accepted_media_type: str | None = None,
        renderer_context: Mapping[str, Any] | None = None,
    ) -> bytes:
        """Render ``{"columns": [...], "rows": [[...]]}`` as CSV bytes.

        Args:
            data: The table, or an error body.
            accepted_media_type: Unused; required by DRF.
            renderer_context: Unused; required by DRF.

        Returns:
            UTF-8 encoded CSV.
        """
        if isinstance(data, Mapping) and "columns" in data:
            table: Mapping[str, Any] = data
        else:
            detail = data.get("detail", "") if isinstance(data, Mapping) else data
            table = {"columns": ["detail"], "rows": [[str(detail)]]}
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow([_sanitize_csv_cell(column) for column in table["columns"]])
        for row in table["rows"]:
            writer.writerow([_sanitize_csv_cell(cell) for cell in row])
        return buffer.getvalue().encode("utf-8")


def _report_window(request: Request) -> ReportWindow:
    """Read the ``from`` and ``to`` query parameters of a report request.

    Args:
        request: The incoming request.

    Returns:
        The validated window.

    Raises:
        ValidationError: If a date is malformed, the range is reversed, or it is too long.
    """

    def read_day(name: str) -> date | None:
        raw = request.query_params.get(name)
        if not raw:
            return None
        try:
            return date.fromisoformat(raw)
        except ValueError as exc:
            raise ValidationError({name: "Use a date in YYYY-MM-DD form."}) from exc

    try:
        return report_window(read_day("from"), read_day("to"))
    except ValueError as exc:
        raise ValidationError({"detail": str(exc)}) from exc


class ReportExportThrottle(FailOpenScopedRateThrottle):
    """Export budget for report CSV downloads.

    The default scoped throttle reads ``view.throttle_scope`` on every request, so the report
    views keep their scope under another name. Otherwise the JSON report would use up the budget.
    """

    scope_attr = "report_export_scope"


def _throttle_csv_export(request: Request, view: APIView) -> None:
    """Apply the export rate limit to a CSV download, and only to a CSV download.

    The JSON report loads on every range change, so the 5-an-hour export budget must not cover
    them. The check runs before the report is computed.

    Args:
        request: The incoming request.
        view: The view answering it.

    Raises:
        Throttled: When the client has used up the export budget.
    """
    throttle = ReportExportThrottle()
    if not throttle.allow_request(request, view):
        view.throttled(request, throttle.wait() or 0.0)


def _report_table(request: Request, allowed: tuple[str, ...]) -> str:
    """Read the ``table`` query parameter of a CSV download.

    Args:
        request: The incoming request.
        allowed: Table names this report offers.

    Returns:
        The table name.

    Raises:
        ValidationError: If the table name is not one this report offers.
    """
    table = request.query_params.get("table", "series")
    if table not in allowed:
        raise ValidationError({"table": f"Use one of: {', '.join(allowed)}."})
    return table


def _report_csv_response(columns: list[str], rows: list[list[Any]], filename: str) -> Response:
    """Wrap a CSV table in a response that the renderer writes and the browser saves.

    Args:
        columns: Header cells.
        rows: Body rows.
        filename: Suggested download name.

    Returns:
        The response.
    """
    response = Response({"columns": columns, "rows": rows})
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


class CampusReportView(APIView):
    """Campus analytics for staff: totals, a series, clubs by activity and events by category.

    ``?format=csv&table=series|clubs|categories`` downloads one table. The clubs table has every
    club with a check-in, and the JSON has the first 20.
    """

    permission_classes = [IsAuthenticated]
    renderer_classes = [JSONRenderer, ReportCsvRenderer]
    report_export_scope = "report_export"

    @extend_schema(responses={200: CampusReportSerializer})
    def get(self, request: Request) -> Response:
        """Return the campus report for a date range.

        Args:
            request: The incoming HTTP request. ``from`` and ``to`` are YYYY-MM-DD dates.

        Returns:
            The report as JSON, or one CSV table.

        Raises:
            PermissionDenied: If the caller is not campus staff.
            ValidationError: If the range or the table is invalid.
        """
        user = cast(User, request.user)
        if not user.is_staff:
            raise PermissionDenied("Only campus staff can view campus reports.")
        window = _report_window(request)
        if request.accepted_renderer.format != "csv":
            return Response(CampusReportSerializer(campus_report(window)).data)
        table = _report_table(request, CAMPUS_CSV_TABLES)
        _throttle_csv_export(request, self)
        columns, rows = campus_csv_table(campus_report(window, every_row=True), table)
        return _report_csv_response(
            columns, rows, f"campus-{table}-{window.start}-{window.end}.csv"
        )


class OrganizationReportView(APIView):
    """Analytics for one club or course space, for its staff and its officers.

    ``?format=csv&table=series|events`` downloads one table. The events table has every event, and
    the JSON has the last 20. Students and members get 403.
    """

    permission_classes = [IsAuthenticated]
    renderer_classes = [JSONRenderer, ReportCsvRenderer]
    report_export_scope = "report_export"

    @extend_schema(responses={200: OrganizationReportSerializer})
    def get(self, request: Request, pk: uuid.UUID) -> Response:
        """Return the report for one organization and a date range.

        Args:
            request: The incoming HTTP request. ``from`` and ``to`` are YYYY-MM-DD dates.
            pk: The organization's id.

        Returns:
            The report as JSON, or one CSV table.

        Raises:
            PermissionDenied: If the caller is neither campus staff nor an officer of it.
            ValidationError: If the range or the table is invalid.
        """
        organization = get_object_or_404(Organization, pk=pk)
        user = cast(User, request.user)
        if not can_manage_organization(user, organization):
            raise PermissionDenied(
                "Only campus staff and officers of this organization can view its report."
            )
        window = _report_window(request)
        if request.accepted_renderer.format != "csv":
            return Response(
                OrganizationReportSerializer(organization_report(organization, window)).data
            )
        table = _report_table(request, ORGANIZATION_CSV_TABLES)
        _throttle_csv_export(request, self)
        report = organization_report(organization, window, every_row=True)
        columns, rows = organization_csv_table(report, table)
        slug = organization.slug
        return _report_csv_response(
            columns, rows, f"{slug}-{table}-{window.start}-{window.end}.csv"
        )


def _setup_staff(request: Request) -> User:
    """Return the signed-in user, who must be campus staff to use the setup page.

    Args:
        request: The incoming HTTP request.

    Returns:
        The staff member.

    Raises:
        PermissionDenied: If the caller is not campus staff.
    """
    user = cast(User, request.user)
    if not user.is_staff:
        raise PermissionDenied("Only campus staff can use the setup page.")
    return user


class SetupHealthView(APIView):
    """The setup page: what ``engage_doctor`` finds, and the first-run checklist (staff only)."""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses=SetupHealthSerializer)
    def get(self, request: Request) -> Response:
        """Run the checks that need no request to another system.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response containing the findings and the checklist.
        """
        _setup_staff(request)
        return Response(
            SetupHealthSerializer(
                {
                    "generated_at": timezone.now(),
                    "checks": local_check_rows(),
                    "checklist": checklist_status(),
                    "latest_network_run": latest_network_run(),
                }
            ).data
        )


class SetupNetworkChecksView(APIView):
    """Test the connections to the LMS, in the background worker (staff only)."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses={202: SetupNetworkRunSerializer})
    def post(self, request: Request) -> Response:
        """Queue one test. Its results come with the setup page once it is finished.

        Args:
            request: The incoming HTTP request. Its body is not used.

        Returns:
            Response with status 202, containing the waiting test.

        Raises:
            Throttled: Within five minutes of the last test, whoever asked for it.
        """
        user = _setup_staff(request)
        try:
            run = request_network_checks(user)
        except TooSoonError as error:
            raise Throttled(wait=error.seconds) from None
        return Response(SetupNetworkRunSerializer(run).data, status=status.HTTP_202_ACCEPTED)


class SetupAcknowledgeView(APIView):
    """Mark a checklist item that Engage cannot check as done (staff only)."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=SetupAcknowledgeSerializer, responses={204: None})
    def post(self, request: Request) -> Response:
        """Mark the item as done, or change its note.

        Args:
            request: The incoming HTTP request, with the item's ``key`` and an optional ``note``.

        Returns:
            Empty response.
        """
        user = _setup_staff(request)
        body = SetupAcknowledgeSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        acknowledge_item(user, body.validated_data["key"], body.validated_data["note"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class SetupUnacknowledgeView(APIView):
    """Take back the mark on a checklist item (staff only)."""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses={204: None})
    def delete(self, request: Request, key: str) -> Response:
        """Mark the item as not done.

        Args:
            request: The incoming HTTP request.
            key: Key of a manual checklist item.

        Returns:
            Empty response, also when the item was not marked.

        Raises:
            NotFound: If there is no manual item with this key.
        """
        user = _setup_staff(request)
        if key not in MANUAL_KEYS:
            raise NotFound()
        unacknowledge_item(user, key)
        return Response(status=status.HTTP_204_NO_CONTENT)


class SetupTestEmailView(APIView):
    """Send a test email to the staff member who asks for it (staff only)."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses={204: None})
    def post(self, request: Request) -> Response:
        """Queue the email. The address always comes from the caller's own account.

        Args:
            request: The incoming HTTP request. Its body is not used.

        Returns:
            Empty response. The background worker sends the email.

        Raises:
            Throttled: After three emails in one hour.
        """
        user = _setup_staff(request)
        try:
            queue_test_email(user)
        except TooSoonError as error:
            raise Throttled(wait=error.seconds) from None
        return Response(status=status.HTTP_204_NO_CONTENT)


class UserRecommendationsView(APIView):
    """Return personalized peer-based organization recommendations for current user."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses={status.HTTP_200_OK: RecommendationSerializer(many=True)},
    )
    def get(self, request: Request) -> Response:
        """Get recommended clubs based on peers in shared courses and programs.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response containing list of recommended organizations with peer buckets.
        """
        user = cast(User, request.user)
        recommendations = recommended_organizations_for(user)
        serializer = RecommendationSerializer(recommendations, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class MyCourseDataView(APIView):
    """Return the course and group data Engage mirrors for the current user."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses={status.HTTP_200_OK: CourseDataCourseSerializer(many=True)},
    )
    def get(self, request: Request) -> Response:
        """List the courses and groups Engage holds about the caller, with last sync times.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response with one entry per enrolment, without LMS usernames or identifiers.
        """
        user = cast(User, request.user)
        return Response(
            CourseDataCourseSerializer(course_data_for(user), many=True).data,
            status=status.HTTP_200_OK,
        )


class ThemeView(APIView):
    """Public, cacheable institution theme used to brand the SPA."""

    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]
    serializer_class = ThemeSerializer

    @extend_schema(responses=ThemeSerializer, auth=[])
    def get(self, request: Request) -> Response:
        """Return the resolved preset, primary colour, logo URL, brand name and campus time zone.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response with the theme and a public ``Cache-Control`` header.
        """
        response = Response(ThemeSerializer(dict(resolve_theme())).data)
        response["Cache-Control"] = "public, max-age=300"
        return response


class UserPreferencesView(APIView):
    """View and update user privacy and signal-sharing preferences."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses={status.HTTP_200_OK: UserPreferencesSerializer},
    )
    def get(self, request: Request) -> Response:
        """Retrieve current user's preferences.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response containing user preferences.
        """
        user = cast(User, request.user)
        return Response(
            {"share_course_signals": user.share_course_signals},
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        request=UserPreferencesSerializer,
        responses={status.HTTP_200_OK: UserPreferencesSerializer},
    )
    def patch(self, request: Request) -> Response:
        """Update current user's preferences such as course signal sharing.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response containing updated user preferences.
        """
        user = cast(User, request.user)
        serializer = UserPreferencesSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        if "share_course_signals" in serializer.validated_data:
            user.share_course_signals = serializer.validated_data["share_course_signals"]
            user.save(update_fields=["share_course_signals"])
        return Response(
            {"share_course_signals": user.share_course_signals},
            status=status.HTTP_200_OK,
        )


@extend_schema_view(
    get=extend_schema(
        parameters=[
            OpenApiParameter(
                name="unread",
                type=OpenApiTypes.BOOL,
                required=False,
                description="Set to 1 to list only unread notifications.",
            )
        ]
    )
)
class MyNotificationsView(ListAPIView):
    """Paginated in-app notifications for the signed-in learner, newest first."""

    serializer_class = NotificationSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self) -> QuerySet[Notification]:
        """Return only the caller's notifications, optionally filtered to unread.

        Returns:
            Queryset ordered newest first.
        """
        if getattr(self, "swagger_fake_view", False):
            return Notification.objects.none()
        user = cast(User, self.request.user)
        queryset = inbox_rows_for(user)
        if self.request.query_params.get("unread") in {"1", "true"}:
            queryset = queryset.filter(read_at__isnull=True)
        return queryset.order_by("-created_at", "id")


class MyNotificationsReadView(APIView):
    """Mark the caller's notifications as read, by id or all of them."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=NotificationReadSerializer, responses={200: OpenApiTypes.OBJECT})
    def post(self, request: Request) -> Response:
        """Mark the given ids, or every unread notification, as read.

        Ids that belong to other users are ignored.

        Args:
            request: The incoming request with ``ids`` or ``all``.

        Returns:
            Response with the number of notifications updated.
        """
        user = cast(User, request.user)
        serializer = NotificationReadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ids = None if serializer.validated_data.get("all") else serializer.validated_data["ids"]
        updated = mark_notifications_read(user, ids=ids)
        return Response({"updated": updated}, status=status.HTTP_200_OK)


class MyNotificationPreferencesView(APIView):
    """Per-kind email and in-app choices for the signed-in learner."""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses={200: NotificationPreferencesResponseSerializer})
    def get(self, request: Request) -> Response:
        """List every notification kind with its effective channels.

        Args:
            request: The incoming request.

        Returns:
            Response with the ``preferences`` table.
        """
        user = cast(User, request.user)
        return Response({"preferences": list_channel_preferences(user)}, status=status.HTTP_200_OK)

    @extend_schema(
        request=NotificationPreferenceUpdateSerializer,
        responses={200: NotificationPreferencesResponseSerializer},
    )
    def patch(self, request: Request) -> Response:
        """Change one or more channels and return the full table.

        Args:
            request: The incoming request with a ``preferences`` list of changes.

        Returns:
            Response with the updated ``preferences`` table.

        Raises:
            ValidationError: If a change turns off a transactional email.
        """
        user = cast(User, request.user)
        serializer = NotificationPreferenceUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                for change in serializer.validated_data["preferences"]:
                    set_channel_preference(
                        user,
                        change["kind"],
                        email=change.get("email"),
                        in_app=change.get("in_app"),
                        push=change.get("push"),
                    )
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict) from exc
        return Response({"preferences": list_channel_preferences(user)}, status=status.HTTP_200_OK)


class MyPushSubscriptionsView(APIView):
    """Web push for the signed-in learner: the VAPID public key, and this device's subscription."""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses={200: PushConfigSerializer})
    def get(self, request: Request) -> Response:
        """Say whether push is set up, and return the public key to subscribe with.

        Args:
            request: The incoming request.

        Returns:
            Response with ``enabled`` and ``public_key`` (null when push is off).
        """
        enabled = push_enabled()
        config = {
            "enabled": enabled,
            "public_key": settings.ENGAGE_VAPID_PUBLIC_KEY if enabled else None,
        }
        return Response(PushConfigSerializer(config).data)

    @extend_schema(request=PushSubscriptionSerializer, responses={204: None})
    def post(self, request: Request) -> Response:
        """Store this device's push subscription. Posting the same device again is harmless.

        Args:
            request: The incoming request with the browser's ``endpoint`` and ``keys``.

        Returns:
            Empty 204 response, or 409 when push is not set up on this server.

        Raises:
            ValidationError: If the endpoint or keys are not acceptable.
        """
        _limit_action(request, self, "push_subscribe")
        if not push_enabled():
            return Response(
                {"detail": "Web push is not set up on this server."},
                status=status.HTTP_409_CONFLICT,
            )
        serializer = PushSubscriptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = cast(User, request.user)
        try:
            subscribe_device(
                user,
                endpoint=data["endpoint"],
                p256dh=data["keys"]["p256dh"],
                auth=data["keys"]["auth"],
                user_agent=request.META.get("HTTP_USER_AGENT", ""),
            )
        except DjangoValidationError as exc:
            raise ValidationError({"endpoint": exc.messages}) from exc
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(request=PushUnsubscribeSerializer, responses={204: None})
    def delete(self, request: Request) -> Response:
        """Remove one of the learner's device subscriptions. Unknown endpoints are ignored.

        Args:
            request: The incoming request with the device's ``endpoint``.

        Returns:
            Empty 204 response.
        """
        serializer = PushUnsubscribeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = cast(User, request.user)
        unsubscribe_device(user, endpoint=serializer.validated_data["endpoint"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class MyPushSubscriptionCheckView(APIView):
    """Tell the signed-in learner whether a browser's push endpoint is one of their own devices."""

    permission_classes = [IsAuthenticated]
    throttle_scope = "push_subscribe"

    @extend_schema(request=PushCheckSerializer, responses={200: PushStatusSerializer})
    def post(self, request: Request) -> Response:
        """Check one endpoint. POST keeps the endpoint out of the URL and the access logs.

        Args:
            request: The incoming request with the browser's ``endpoint``.

        Returns:
            Response with ``subscribed``: True only for this learner's own device.
        """
        serializer = PushCheckSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = cast(User, request.user)
        subscribed = device_is_subscribed(user, endpoint=serializer.validated_data["endpoint"])
        return Response(PushStatusSerializer({"subscribed": subscribed}).data)


# Room for the multipart boundaries and field names on top of the image itself.
_MULTIPART_OVERHEAD_BYTES = 64 * 1024


class MediaUploadView(APIView):
    """Upload a logo or cover image for a club the caller manages."""

    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser]
    throttle_scope = "media_upload"

    @extend_schema(
        request=MediaUploadRequestSerializer,
        responses={status.HTTP_201_CREATED: MediaAssetSerializer},
    )
    def post(self, request: Request) -> Response:
        """Validate and store an image; attach it afterwards with PATCH organizations/{id}.

        Args:
            request: Multipart request with ``organization``, ``kind``, ``file`` and ``alt_text``.

        Returns:
            The stored asset, with the URL it will be served from.

        Raises:
            NotFound: If the organization does not exist.
        """
        declared = request.META.get("CONTENT_LENGTH", "")
        if declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES + _MULTIPART_OVERHEAD_BYTES:
            return Response(
                {"detail": "Images must be 5 MB or smaller."},
                status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
        serializer = MediaUploadRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        organization = Organization.objects.filter(pk=data["organization"]).first()
        if organization is None:
            raise NotFound("Club not found.")
        asset = upload_media(
            cast(User, request.user),
            organization,
            kind=data["kind"],
            upload=data["file"],
            alt_text=data.get("alt_text", ""),
        )
        return Response(
            MediaAssetSerializer(asset, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class UserDataExportView(APIView):
    """Download a JSON export of all personal data held for the signed-in user."""

    permission_classes = [IsAuthenticated]
    throttle_scope = "export"

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def get(self, request: Request) -> Response:
        """Build, audit, and return the caller's personal data export as JSON."""
        user = cast(User, request.user)
        payload = export_user_data(user)
        record("user.exported", user, actor=user)
        response = Response(payload, status=status.HTTP_200_OK)
        response["Content-Disposition"] = 'attachment; filename="engage-data-export.json"'
        response["Cache-Control"] = "no-store"
        return response


class UserAccountDeleteView(APIView):
    """Permanently anonymize the signed-in user's account and end their session."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        request=UserAccountDeleteRequestSerializer,
        responses={status.HTTP_200_OK: UserAccountDeleteResponseSerializer},
    )
    def post(self, request: Request) -> Response:
        """Validate typed ``DELETE`` confirmation, tombstone the user, and log out."""
        serializer = UserAccountDeleteRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = cast(User, request.user)
        erase_own_account(user)
        auth_logout(request._request)
        response = Response({"status": "erased"}, status=status.HTTP_200_OK)
        response["Cache-Control"] = "no-store"
        return response


def _appointment_fields(request: Request) -> dict[str, Any]:
    """Read the officer seat fields from an appointment request.

    Args:
        request: The appointment request. Its body may name a free-text title, a position of
            the club, a term and an end date.

    Returns:
        Keyword arguments for ``appoint_officer``.

    Raises:
        ValidationError: If the body is not a JSON object or a field is not valid.
    """
    if not isinstance(request.data, dict):
        raise ValidationError("Expected a JSON object in request body.")
    serializer = OfficerAppointSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    return {
        "title": data["officer_title"],
        "position": data["position"],
        "term": data["term"],
        "ends_on": data["ends_on"],
    }


@extend_schema_view(
    list=extend_schema(
        parameters=[
            OpenApiParameter(
                name="context",
                type=OpenApiTypes.UUID,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Filter organizations associated with LTI context",
            ),
            OpenApiParameter(
                name="q",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Search club names, descriptions, taglines and slugs; ranked on PostgreSQL"
                ),
            ),
        ]
    )
)
@method_decorator(ensure_csrf_cookie, name="dispatch")
class OrganizationViewSet(ApiTokenReadMixin, viewsets.ModelViewSet):
    """List, retrieve, create, and manage campus organizations."""

    queryset = Organization.objects.none()
    permission_classes = [IsAuthenticated]
    authentication_classes = [ApiTokenAuthentication, SessionAuthentication]
    api_token_scopes = {
        "list": ApiScope.READ_ORGANIZATIONS,
        "retrieve": ApiScope.READ_ORGANIZATIONS,
    }
    # Organizations are archived, never deleted: membership and history rows reference them. The
    # delete method is listed only so that destroy can refuse it; officer positions delete on
    # their own route.
    http_method_names = ["get", "post", "put", "patch", "delete", "head", "options"]
    filterset_fields = ["category", "visibility", "status", "membership_policy", "slug"]
    search_fields = ["name", "description", "tagline", "slug"]
    ordering_fields = ["name", "created_at"]
    ordering = ["name"]

    @staticmethod
    def _lookup_filter(lookup_val: str | None) -> Q:
        """Return Q filter matching either primary key UUID or slug.

        Args:
            lookup_val: Raw string from URL kwargs.

        Returns:
            Q filter object for pk or slug.
        """
        try:
            parsed = uuid.UUID(str(lookup_val))
            return Q(pk=parsed) | Q(slug=lookup_val)
        except (ValueError, AttributeError, TypeError):
            return Q(slug=lookup_val)

    def filter_queryset(self, queryset: QuerySet[Any]) -> QuerySet[Any]:
        """Apply the DRF filters, and the ``q`` text search on the directory.

        On PostgreSQL the search orders by relevance unless the caller asked for an ordering.

        Args:
            queryset: Organization queryset to filter.

        Returns:
            Filtered and ordered queryset.
        """
        if self.action != "list":
            return super().filter_queryset(queryset)
        searched = text_search(
            queryset,
            self.request.query_params.get("q", ""),
            title_field="name",
            body_field="description",
            extra_body_fields=("tagline",),
            contains_fields=("slug",),
        )
        result = super().filter_queryset(searched)
        if SEARCH_RANK in result.query.annotations and not self.request.query_params.get(
            "ordering"
        ):
            return result.order_by(f"-{SEARCH_RANK}", "name", "id")
        return result

    def get_queryset(self) -> QuerySet[Organization]:
        """Return organizations visible to the caller, annotated for serialization.

        Returns:
            QuerySet of visible Organization instances.
        """
        if getattr(self, "swagger_fake_view", False):
            return Organization.objects.none()
        user = cast(User, self.request.user)
        qs = visible_organizations_for(
            user,
            include_former_course_spaces=self.action == "retrieve",
            include_managed_inactive=self.action in {"retrieve", "renewal", "reactivate"},
        )
        if self.is_token_request():
            # A token reads clubs only. Course spaces are never public, whatever their visibility.
            qs = qs.filter(kind=Organization.Kind.CLUB)
        context_param = self.request.query_params.get("context")
        if context_param and self.action != "associate_context":
            grant = grant_for_context(self.request, context_param)
            if not grant or not grant.context_id:
                raise PermissionDenied("Active launch grant for this context is required.")
            # The context narrows lists only. A detail lookup stays governed by visibility, so a
            # course space or recommended club the viewer can see still opens under its context.
            if self.action == "list":
                qs = qs.filter(context_associations__context_id=grant.context_id)
        return self._annotate_for_caller(qs.select_related("course", "site_group", "logo", "cover"))

    def get_object(self) -> Organization:
        """Retrieve organization by primary key UUID or slug.

        Returns:
            Matching Organization instance.

        Raises:
            Http404: If no organization matches the UUID or slug.
        """
        queryset = self.filter_queryset(self.get_queryset())
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        lookup_val = self.kwargs.get(lookup_url_kwarg)
        obj = get_object_or_404(queryset, self._lookup_filter(lookup_val))
        self.check_object_permissions(self.request, obj)
        return obj

    def _annotate_for_caller(self, queryset: QuerySet[Organization]) -> QuerySet[Organization]:
        """Annotate member count and the caller's membership so serializers never query per row.

        Args:
            queryset: Organization queryset to annotate.

        Returns:
            Queryset annotated with active_member_count, my_state, my_role and is_following.
        """
        user = getattr(self.request, "user", None)
        if not user or not user.is_authenticated or not isinstance(user, User):
            return queryset.annotate(
                active_member_count=Count(
                    "memberships", filter=Q(memberships__state=Membership.State.ACTIVE)
                ),
                my_state=models.Value(None, output_field=models.CharField(null=True)),
                my_role=models.Value(None, output_field=models.CharField(null=True)),
                is_following=models.Value(False, output_field=models.BooleanField()),
            )
        mine = Membership.objects.filter(organization=OuterRef("pk"), user_id=user.pk)
        following = Follow.objects.filter(organization=OuterRef("pk"), user_id=user.pk)
        return queryset.annotate(
            active_member_count=Count(
                "memberships", filter=Q(memberships__state=Membership.State.ACTIVE)
            ),
            my_state=Subquery(mine.values("state")),
            my_role=Subquery(mine.values("role")),
            is_following=Exists(following),
        )

    def _detail_response(
        self, org: Organization, http_status: int = status.HTTP_200_OK
    ) -> Response:
        """Serialize an organization returned by a service, with the caller's annotations.

        Args:
            org: Organization returned by the service layer.
            http_status: HTTP status code for the response.

        Returns:
            Response containing the organization details.
        """
        fresh = self._annotate_for_caller(Organization.objects.filter(pk=org.pk)).get()
        return Response(
            OrganizationDetailSerializer(fresh, context={"request": self.request}).data,
            status=http_status,
        )

    def get_serializer_class(self) -> type:
        """Select serializer class based on the current action.

        Returns:
            Serializer class appropriate for the action.
        """
        if self.is_token_request():
            return PublicOrganizationSerializer
        if self.action == "list":
            return OrganizationListSerializer
        if self.action in ("update", "partial_update"):
            return OrganizationUpdateSerializer
        if self.action == "create":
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
        return self._detail_response(org, status.HTTP_201_CREATED)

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
        return self._detail_response(updated)

    @action(detail=True, methods=["post"])
    def archive(self, request: Request, pk: str | None = None) -> Response:
        """Archive the organization (campus staff only, enforced by the service).

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key.

        Returns:
            Response containing the archived organization details.
        """
        user = cast(User, request.user)
        archived = archive_organization(user, self.get_object())
        return self._detail_response(archived)

    @action(detail=True, methods=["post"])
    def reactivate(self, request: Request, pk: str | None = None) -> Response:
        """Make an inactive club active again (campus staff only, enforced by the service).

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key or slug.

        Returns:
            Response containing the reactivated organization details.
        """
        user = cast(User, request.user)
        reactivated = reactivate_organization(user, self.get_object())
        return self._detail_response(reactivated)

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

    @extend_schema(
        request=ClubRenewalSubmitSerializer,
        responses={status.HTTP_200_OK: ClubRenewalStatusSerializer},
    )
    @action(detail=True, methods=["get", "post"], url_path="renewal")
    def renewal(self, request: Request, pk: str | None = None) -> Response:
        """Read a club's renewal position, or submit its renewal for the current term.

        Only an active officer of the club may submit. Its officers and campus staff may read it.
        Staff approve or decline the renewal in the review queue.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key or slug.

        Returns:
            Response with the club status, the term, whether the window is open, the grace end, the
            club's renewal and whether the caller may submit.

        Raises:
            PermissionDenied: If the caller reads without being an officer or staff.
        """
        user = cast(User, request.user)
        org = self.get_object()
        if request.method == "POST":
            serializer = ClubRenewalSubmitSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            submit_club_renewal(
                user, org, officers_confirmed=serializer.validated_data["officers_confirmed"]
            )
        elif not can_manage_organization(user, org):
            raise PermissionDenied("Only the club's officers and campus staff can see its renewal.")
        fresh = Organization.objects.get(pk=org.pk)
        position = renewal_status_for(fresh)
        renewed = position.renewal
        can_submit = (
            is_active_officer(user, fresh)
            and position.window_open
            and fresh.kind == Organization.Kind.CLUB
            and fresh.status != Organization.Status.ARCHIVED
            and (renewed is None or renewed.status == OrganizationRenewal.Status.DECLINED)
        )
        payload = {
            "club_status": fresh.status,
            "term": position.term,
            "window_open": position.window_open,
            "grace_ends_on": position.grace_ends_on,
            "can_submit": can_submit,
            "renewal": renewed,
        }
        return Response(ClubRenewalStatusSerializer(payload).data)

    @extend_schema(
        request=None,
        responses={status.HTTP_200_OK: FollowStateSerializer},
    )
    @action(
        detail=True,
        methods=["post", "delete"],
        http_method_names=["post", "delete", "options"],
    )
    def follow(self, request: Request, pk: str | None = None) -> Response:
        """Follow a visible club, or stop following it, without joining.

        A repeated POST or DELETE changes nothing. DELETE works even when the club is no longer
        visible, so a student can always stop following it.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key or slug.

        Returns:
            Response with ``is_following`` for the caller.
        """
        user = cast(User, request.user)
        if request.method == "DELETE":
            target = Organization.objects.filter(self._lookup_filter(pk)).first()
            if target is not None:
                unfollow_organization(user, target)
            return Response({"is_following": False})
        follow_organization(user, self.get_object())
        return Response({"is_following": True})

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="search",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Keep members whose display name contains this text, ignoring case. Managers "
                    "also match email addresses. Text shorter than 2 characters is ignored."
                ),
            ),
        ]
    )
    @action(detail=True, methods=["get"])
    def members(self, request: Request, pk: str | None = None) -> Response:
        """List members with role-dependent detail.

        Managers (campus staff and active officers) see memberships in the state named by
        `?status=` (default active; `pending` is the approval queue). Everyone else sees the
        public roster of active members, except in a course, group or program space, where
        only managers may read the roster and everyone else gets 403.

        `?search=` narrows the list by display name. It matches email addresses for managers only,
        so nobody else can test whether an address belongs to the club.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key.

        Returns:
            Response containing list of member records.

        Raises:
            PermissionDenied: If the organization is a course space and the caller is not a manager.
            ValidationError: If the search text contains a NUL character.
        """
        user = cast(User, request.user)
        # Skip filter backends: `status` here is a membership state, not the organization filter.
        org = get_object_or_404(self.get_queryset(), self._lookup_filter(pk))
        self.check_object_permissions(self.request, org)
        if not roster_is_visible_to(user, org):
            raise PermissionDenied("Only managers can see this course space's roster.")
        memberships = Membership.objects.filter(organization=org).select_related(
            "organization__logo", "user", "term"
        )
        manages = can_manage_organization(user, org)
        memberships = search_roster(
            memberships, request.query_params.get("search", ""), match_email=manages
        )
        if manages:
            state = request.query_params.get("status", Membership.State.ACTIVE)
            queue = memberships.filter(state=state).order_by("user__display_name")
            return Response(
                MembershipSerializer(queue, many=True, context={"request": request}).data
            )
        roster = memberships.filter(state=Membership.State.ACTIVE).order_by("user__display_name")
        return Response(
            PublicMemberSerializer(roster, many=True, context={"request": request}).data
        )

    @extend_schema(
        request={
            "application/json": {
                "type": "object",
                "properties": {"context": {"type": "string", "format": "uuid"}},
                "required": ["context"],
            }
        },
        responses={200: OpenApiTypes.OBJECT},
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
            ValidationError: If no context identifier is provided.
            PermissionDenied: If active elevated grant is missing or expired.
        """
        user = cast(User, request.user)
        org = get_object_or_404(visible_organizations_for(user), self._lookup_filter(pk))
        self.check_object_permissions(request, org)
        if not isinstance(request.data, dict):
            raise ValidationError("Expected a JSON object in request body.")
        data_context = request.data.get("context")
        context_val = (
            data_context
            or request.query_params.get("context")
            or getattr(request, "lti_context", None)
            or getattr(request, "launch_context", None)
        )
        if not context_val:
            raise ValidationError("An active LTI context is required to associate.")

        context_id = getattr(context_val, "pk", context_val)
        grant = grant_for_context(request, context_id)
        now = timezone.now()
        if (
            not grant
            or not grant.elevated_role_expires_at
            or grant.elevated_role_expires_at <= now
            or not grant.context
        ):
            raise PermissionDenied("Active elevated permissions in this context are required.")

        associate_organization(
            user,
            grant.context,
            org,
            launch_grant=grant,
            current_session_key=grant.session_key,
        )
        return Response(
            {
                "detail": "Organization associated with context.",
                "context_id": str(grant.context.pk),
            },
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
        membership = self._target_membership(request, org)
        updated = appoint_officer(user, membership, **_appointment_fields(request))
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
        updated = remove_officer_role(user, self._target_membership(request, org))
        return Response(MembershipSerializer(updated, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="approve-membership")
    def approve_membership(self, request: Request, pk: str | None = None) -> Response:
        """Approve a pending membership request (officers and campus staff).

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key.

        Returns:
            Response with the approved membership record.
        """
        user = cast(User, request.user)
        org = self.get_object()
        approved = approve_membership(user, self._target_membership(request, org))
        return Response(MembershipSerializer(approved, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="decline-membership")
    def decline_membership(self, request: Request, pk: str | None = None) -> Response:
        """Decline a pending membership request (officers and campus staff).

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key.

        Returns:
            Response with the declined membership record.
        """
        user = cast(User, request.user)
        org = self.get_object()
        declined = decline_membership(user, self._target_membership(request, org))
        return Response(MembershipSerializer(declined, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="remove-member")
    def remove_member(self, request: Request, pk: str | None = None) -> Response:
        """Remove an active ordinary member (officers and campus staff).

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key.

        Returns:
            Response with the removed membership record.
        """
        user = cast(User, request.user)
        org = self.get_object()
        removed = remove_member(user, self._target_membership(request, org))
        return Response(MembershipSerializer(removed, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="restore-membership")
    def restore_membership(self, request: Request, pk: str | None = None) -> Response:
        """Restore a removed member (officers and campus staff).

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key.

        Returns:
            Response with the restored membership record.
        """
        user = cast(User, request.user)
        org = self.get_object()
        restored = restore_membership(user, self._target_membership(request, org))
        return Response(MembershipSerializer(restored, context={"request": request}).data)

    @extend_schema(responses=AuditEventSerializer(many=True))
    @action(detail=True, methods=["get"], url_path="audit-events", filter_backends=[])
    def audit_events(self, request: Request, pk: str | None = None) -> Response:
        """List recent audit events for this organization (officers and campus staff).

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key or slug.

        Returns:
            Paginated list of audit log entries for the organization.

        Raises:
            PermissionDenied: If caller is neither an active officer nor campus staff.
        """
        user = cast(User, request.user)
        org = get_object_or_404(self.get_queryset(), self._lookup_filter(pk))
        self.check_object_permissions(request, org)
        if not can_manage_organization(user, org):
            raise PermissionDenied("Only officers and campus staff can view club activity.")
        events = (
            AuditEvent.objects.filter(organization=org)
            .select_related("actor")
            .order_by("-at", "-id")
        )
        if not user.is_staff:
            # Staff review of a report, and the hide it can cause, is campus staff business. The
            # club's officers see neither, so no staff note reaches them. Nor do they see that an
            # answer was removed, which would explain a change in an event's feedback results.
            events = events.exclude(action__startswith="content_report.").exclude(
                action__in=("announcement.hidden_pending_review", "feedback.deleted")
            )
        page = self.paginate_queryset(events)
        target_events = page if page is not None else list(events)
        candidate_ids: list[uuid.UUID] = []
        for ev in target_events:
            if isinstance(ev.changes, dict) and "display_name" in ev.changes:
                raw_uid = ev.changes.get("user_id")
                if raw_uid is not None:
                    try:
                        candidate_ids.append(uuid.UUID(str(raw_uid)))
                    except (ValueError, TypeError, AttributeError):
                        continue
        tombstoned_user_ids: set[str] = (
            {
                str(pk)
                for pk in User.objects.filter(
                    pk__in=candidate_ids, deleted_at__isnull=False
                ).values_list("pk", flat=True)
            }
            if candidate_ids
            else set()
        )
        serializer = AuditEventSerializer(
            target_events,
            many=True,
            context={"tombstoned_user_ids": tombstoned_user_ids},
        )
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    @extend_schema(responses=AnnouncementSerializer(many=True))
    @action(detail=True, methods=["get"], url_path="announcements", filter_backends=[])
    def announcements(self, request: Request, pk: str | None = None) -> Response:
        """List the updates the caller may read, newest first, up to the feed limit.

        Members see all-members updates. Officers and campus staff also see officer-only ones.
        Everyone else gets an empty list. Removed updates never appear.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key or slug.

        Returns:
            Response containing announcement records.
        """
        user = cast(User, request.user)
        org = self.get_object()
        feed = list(visible_announcements_for(user, org)[:ANNOUNCEMENT_FEED_LIMIT])
        context = {"request": request, "manages": can_manage_organization(user, org)}
        return Response(AnnouncementSerializer(feed, many=True, context=context).data)

    @announcements.mapping.post
    @extend_schema(
        request=AnnouncementWriteSerializer,
        responses={201: AnnouncementSerializer},
    )
    def create_announcement(self, request: Request, pk: str | None = None) -> Response:
        """Post an update for the club's members, or for its officers only.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key or slug.

        Returns:
            Response containing the new announcement, with status 201.
        """
        user = cast(User, request.user)
        org = self.get_object()
        serializer = AnnouncementWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        post = post_announcement(
            user, org, title=data["title"], body=data["body"], audience=data["audience"]
        )
        context = {"request": request, "manages": True}
        return Response(
            AnnouncementSerializer(post, context=context).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(
        request=AnnouncementEditSerializer,
        responses={200: AnnouncementSerializer},
    )
    @action(
        detail=True,
        methods=["patch"],
        url_path=r"announcements/(?P<announcement_id>[0-9a-fA-F-]{36})",
        filter_backends=[],
    )
    def update_announcement(
        self, request: Request, pk: str | None = None, announcement_id: str | None = None
    ) -> Response:
        """Change an update's title or body. Only its author may, within 24 hours of posting.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key or slug.
            announcement_id: Announcement primary key.

        Returns:
            Response containing the updated announcement.
        """
        user = cast(User, request.user)
        org = self.get_object()
        post = get_object_or_404(
            Announcement.objects.select_related("organization", "author"),
            pk=announcement_id,
            organization=org,
        )
        serializer = AnnouncementEditSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updated = edit_announcement(
            user,
            post,
            title=serializer.validated_data.get("title"),
            body=serializer.validated_data.get("body"),
        )
        context = {"request": request, "manages": can_manage_organization(user, org)}
        return Response(AnnouncementSerializer(updated, context=context).data)

    @extend_schema(responses={200: AnnouncementSerializer})
    @action(
        detail=True,
        methods=["post"],
        url_path=r"announcements/(?P<announcement_id>[0-9a-fA-F-]{36})/remove",
        filter_backends=[],
    )
    def remove_update(
        self, request: Request, pk: str | None = None, announcement_id: str | None = None
    ) -> Response:
        """Remove an update for everyone, and delete the inbox items it produced.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key or slug.
            announcement_id: Announcement primary key.

        Returns:
            Response containing the removed announcement.
        """
        user = cast(User, request.user)
        org = self.get_object()
        post = get_object_or_404(
            Announcement.objects.select_related("organization", "author"),
            pk=announcement_id,
            organization=org,
        )
        removed = remove_announcement(user, post)
        context = {"request": request, "manages": can_manage_organization(user, org)}
        return Response(AnnouncementSerializer(removed, context=context).data)

    def destroy(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Refuse to delete a club. Clubs are archived instead.

        Args:
            request: The incoming HTTP request.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Raises:
            MethodNotAllowed: Always.
        """
        raise MethodNotAllowed(request.method or "")

    def _position_in(
        self, org: Organization, position_id: str | None, *, viewer: User
    ) -> OfficerPosition:
        """Find one of the club's officer positions by id, flagged for the viewer.

        Args:
            org: The club the position must belong to.
            position_id: The position's primary key from the URL.
            viewer: The user making the request.

        Returns:
            The matching OfficerPosition, annotated with ``held_by_me``.

        Raises:
            NotFound: If the club has no position with that id.
        """
        position = (
            list_officer_positions(org, viewer=viewer).filter(pk=position_id).first()
            if position_id is not None
            else None
        )
        if position is None:
            raise NotFound("Position not found.")
        return position

    @extend_schema(responses=OfficerPositionSerializer(many=True))
    @action(detail=True, methods=["get"], url_path="positions", filter_backends=[])
    def positions(self, request: Request, pk: str | None = None) -> Response:
        """List the club's officer positions, with their handover notes.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key or slug.

        Returns:
            Response containing the positions in display order.

        Raises:
            PermissionDenied: If the caller is neither an active officer nor campus staff.
        """
        user = cast(User, request.user)
        org = self.get_object()
        if not can_manage_organization(user, org):
            raise PermissionDenied("Only officers and campus staff can see officer positions.")
        return Response(
            OfficerPositionSerializer(list_officer_positions(org, viewer=user), many=True).data
        )

    @positions.mapping.post
    @extend_schema(
        request=OfficerPositionWriteSerializer,
        responses={201: OfficerPositionSerializer},
    )
    def create_position(self, request: Request, pk: str | None = None) -> Response:
        """Add an officer position to the club (campus staff only).

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key or slug.

        Returns:
            Response containing the new position, with status 201.
        """
        user = cast(User, request.user)
        org = self.get_object()
        serializer = OfficerPositionWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        position = create_officer_position(user, org, **serializer.validated_data)
        fresh = self._position_in(org, str(position.pk), viewer=user)
        return Response(OfficerPositionSerializer(fresh).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        request=OfficerPositionEditSerializer,
        responses={200: OfficerPositionSerializer},
    )
    @action(
        detail=True,
        methods=["patch"],
        url_path=r"positions/(?P<position_id>[0-9a-fA-F-]{36})",
        filter_backends=[],
    )
    def update_position(
        self, request: Request, pk: str | None = None, position_id: str | None = None
    ) -> Response:
        """Change a position. Campus staff may change any field; an officer, its handover notes.

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key or slug.
            position_id: Officer position primary key.

        Returns:
            Response containing the updated position.
        """
        user = cast(User, request.user)
        org = self.get_object()
        position = self._position_in(org, position_id, viewer=user)
        serializer = OfficerPositionEditSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        update_officer_position(user, position, **serializer.validated_data)
        fresh = self._position_in(org, position_id, viewer=user)
        return Response(OfficerPositionSerializer(fresh).data)

    @extend_schema(responses={204: None})
    @update_position.mapping.delete
    def delete_position(
        self, request: Request, pk: str | None = None, position_id: str | None = None
    ) -> Response:
        """Delete a position that no officer holds (campus staff only).

        Args:
            request: The incoming HTTP request.
            pk: Organization primary key or slug.
            position_id: Officer position primary key.

        Returns:
            Empty response with status 204.
        """
        user = cast(User, request.user)
        org = self.get_object()
        delete_officer_position(user, self._position_in(org, position_id, viewer=user))
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _target_membership(self, request: Request, org: Organization) -> Membership:
        """Resolve the membership named by `membership_id` or `user_id` in the request body.

        Args:
            request: The incoming HTTP request.
            org: Organization the membership must belong to.

        Returns:
            Membership within the organization.

        Raises:
            ValidationError: If neither membership_id nor user_id is provided.
            NotFound: If no such membership exists in the organization.
        """
        if not isinstance(request.data, dict):
            raise ValidationError("Expected a JSON object in request body.")
        membership_id = request.data.get("membership_id")
        user_id = request.data.get("user_id")
        if membership_id:
            membership = Membership.objects.filter(pk=membership_id, organization=org).first()
        elif user_id:
            membership = Membership.objects.filter(user_id=user_id, organization=org).first()
        else:
            raise ValidationError("Either 'user_id' or 'membership_id' is required.")
        if not membership:
            raise NotFound("Membership not found.")
        return membership


class MembershipViewSet(viewsets.ReadOnlyModelViewSet):
    """Inspect and manage individual memberships."""

    queryset = Membership.objects.none()
    permission_classes = [IsAuthenticated]
    serializer_class = MembershipSerializer

    def get_queryset(self) -> QuerySet[Membership]:
        """Return memberships for caller or all for campus staff.

        Returns:
            QuerySet of Membership instances.
        """
        if getattr(self, "swagger_fake_view", False):
            return Membership.objects.none()
        user = cast(User, self.request.user)
        if getattr(user, "is_staff", False):
            return Membership.objects.all().select_related(
                "organization__logo", "organization__cover", "user", "term"
            )
        return (
            Membership.objects.filter(user=user)
            .select_related("organization__logo", "organization__cover", "user", "term")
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
        if not isinstance(request.data, dict):
            raise ValidationError("Expected a JSON object in request body.")
        membership = self.get_object()
        updated = appoint_officer(user, membership, **_appointment_fields(request))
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


class TermViewSet(viewsets.ReadOnlyModelViewSet):
    """List academic terms. Staff maintain them in the Django admin."""

    queryset = Term.objects.none()
    permission_classes = [IsAuthenticated]
    serializer_class = TermSerializer
    # A campus has a handful of terms, and clients want all of them, so the list is not paged.
    pagination_class = None

    def get_queryset(self) -> QuerySet[Term]:
        """Return every term, newest first.

        Returns:
            QuerySet of Term instances.
        """
        if getattr(self, "swagger_fake_view", False):
            return Term.objects.none()
        return Term.objects.all()


def _application_service_fields(data: dict[str, Any]) -> dict[str, Any]:
    """Rename the API's application fields to the names the service takes.

    Args:
        data: Validated input from ClubApplicationWriteSerializer.

    Returns:
        The same values keyed by the service's keyword names.
    """
    fields = dict(data)
    if "proposed_name" in fields:
        fields["name"] = fields.pop("proposed_name")
    if "proposed_slug" in fields:
        fields["slug"] = fields.pop("proposed_slug")
    return fields


class ClubApplicationViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    """Club applications: start and edit a draft, add founders, send it to staff, and review it.

    A person sees their own applications and the ones they are a founder of. Staff see all of
    them. Anyone else gets a 404, so a stranger cannot tell that a draft exists.
    """

    queryset = OrganizationApplication.objects.none()
    permission_classes = [IsAuthenticated]
    filter_backends: list[Any] = []
    http_method_names = ["get", "post", "patch", "head", "options"]
    # Set per action: only the founders action is throttled.
    throttle_scope = None

    def get_queryset(self) -> QuerySet[OrganizationApplication]:
        """Return the applications the caller may read, newest first.

        Returns:
            Visible applications with founders and the created club loaded. The list may be
            narrowed with ``?status=``.
        """
        if getattr(self, "swagger_fake_view", False):
            return OrganizationApplication.objects.none()
        user = cast(User, self.request.user)
        queryset = (
            visible_applications_for(user)
            .select_related("created_organization")
            .prefetch_related("founders__user")
        )
        requested = self.request.query_params.get("status")
        if self.action == "list" and requested:
            queryset = queryset.filter(status=requested)
        return queryset.order_by("-created_at", "id")

    def get_serializer_class(self) -> type:
        """Pick the input shape for writes and the read shape otherwise.

        Returns:
            The serializer class for the action.
        """
        if self.action in {"create", "partial_update"}:
            return ClubApplicationWriteSerializer
        return ClubApplicationSerializer

    def _respond(
        self, application_pk: uuid.UUID, http_status: int = status.HTTP_200_OK
    ) -> Response:
        """Serialize an application as it is now, with the caller's permissions.

        Args:
            application_pk: The application's primary key.
            http_status: The HTTP status to return.

        Returns:
            Response containing the application.
        """
        fresh = self.get_queryset().get(pk=application_pk)
        return Response(
            ClubApplicationSerializer(fresh, context=self.get_serializer_context()).data,
            status=http_status,
        )

    @extend_schema(
        request=ClubApplicationWriteSerializer,
        responses={status.HTTP_201_CREATED: ClubApplicationSerializer},
    )
    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Start a club application as a draft. The caller becomes its first founder.

        Args:
            request: The incoming HTTP request.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Returns:
            Response containing the new draft, with status 201.
        """
        serializer = ClubApplicationWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        application = create_club_application(
            cast(User, request.user), **_application_service_fields(serializer.validated_data)
        )
        return self._respond(application.pk, status.HTTP_201_CREATED)

    @extend_schema(
        request=ClubApplicationWriteSerializer,
        responses={status.HTTP_200_OK: ClubApplicationSerializer},
    )
    def partial_update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Change a draft, or an application that staff sent back, as its submitter.

        Args:
            request: The incoming HTTP request.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Returns:
            Response containing the updated application.
        """
        application = self.get_object()
        serializer = ClubApplicationWriteSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        update_club_application(
            cast(User, request.user),
            application,
            **_application_service_fields(serializer.validated_data),
        )
        return self._respond(application.pk)

    @extend_schema(
        request=ClubApplicationFounderAddSerializer,
        responses={status.HTTP_201_CREATED: ClubApplicationSerializer},
    )
    @action(detail=True, methods=["post"], throttle_scope="club_founder")
    def founders(self, request: Request, pk: str | None = None) -> Response:
        """Add a founder by the exact email of their account. The founder is asked to confirm.

        Args:
            request: The incoming HTTP request.
            pk: Application primary key.

        Returns:
            Response containing the application, with status 201.
        """
        application = self.get_object()
        serializer = ClubApplicationFounderAddSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        add_application_founder(
            cast(User, request.user), application, email=serializer.validated_data["email"]
        )
        return self._respond(application.pk, status.HTTP_201_CREATED)

    @extend_schema(request=None, responses={status.HTTP_200_OK: ClubApplicationSerializer})
    @action(detail=True, methods=["post"])
    def confirm(self, request: Request, pk: str | None = None) -> Response:
        """Confirm that the caller is a founder of this application.

        Args:
            request: The incoming HTTP request.
            pk: Application primary key.

        Returns:
            Response containing the application.
        """
        application = self.get_object()
        confirm_application_founder(cast(User, request.user), application)
        return self._respond(application.pk)

    @extend_schema(request=None, responses={status.HTTP_200_OK: ClubApplicationSerializer})
    @action(detail=True, methods=["post"])
    def submit(self, request: Request, pk: str | None = None) -> Response:
        """Send a draft, or an application with requested changes, to staff for review.

        Args:
            request: The incoming HTTP request.
            pk: Application primary key.

        Returns:
            Response containing the submitted application.
        """
        application = self.get_object()
        submit_club_application(cast(User, request.user), application)
        return self._respond(application.pk)

    @extend_schema(
        request=ClubApplicationReviewSerializer,
        responses={status.HTTP_200_OK: ClubApplicationSerializer},
    )
    @action(detail=True, methods=["post"])
    def review(self, request: Request, pk: str | None = None) -> Response:
        """Approve, send back for changes, or decline a submitted application. Staff only.

        Args:
            request: The incoming HTTP request.
            pk: Application primary key.

        Returns:
            Response containing the decided application.

        Raises:
            PermissionDenied: If the caller is not campus staff.
        """
        user = cast(User, request.user)
        if not _is_staff(user):
            raise PermissionDenied("Only campus staff can review club applications.")
        application = self.get_object()
        serializer = ClubApplicationReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        review_club_application(
            user,
            application,
            decision=serializer.validated_data["decision"],
            comment=serializer.validated_data["comment"],
        )
        return self._respond(application.pk)


class ClubRenewalViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """Club renewals for campus staff: the review queue, and approve or decline."""

    queryset = OrganizationRenewal.objects.none()
    permission_classes = [IsAuthenticated]
    filter_backends: list[Any] = []
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self) -> QuerySet[OrganizationRenewal]:
        """Return every renewal, newest first.

        Returns:
            Renewals with their club and term loaded.
        """
        if getattr(self, "swagger_fake_view", False):
            return OrganizationRenewal.objects.none()
        return OrganizationRenewal.objects.select_related("organization", "term").order_by(
            "-submitted_at", "id"
        )

    @extend_schema(responses={status.HTTP_200_OK: ClubRenewalSerializer(many=True)})
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """List renewals by status, defaulting to those awaiting review. Staff only.

        Args:
            request: The incoming HTTP request. ``status`` narrows the list.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Returns:
            A page of renewals.

        Raises:
            PermissionDenied: If the caller is not campus staff.
        """
        if not _is_staff(cast(User, request.user)):
            raise PermissionDenied("Only campus staff can see club renewals.")
        requested = request.query_params.get("status", OrganizationRenewal.Status.SUBMITTED)
        queryset = self.get_queryset().filter(status=requested)
        page = self.paginate_queryset(queryset)
        if page is not None:
            return self.get_paginated_response(ClubRenewalSerializer(page, many=True).data)
        return Response(ClubRenewalSerializer(queryset, many=True).data)

    @extend_schema(
        request=ClubRenewalReviewSerializer,
        responses={status.HTTP_200_OK: ClubRenewalSerializer},
    )
    @action(detail=True, methods=["post"])
    def review(self, request: Request, pk: str | None = None) -> Response:
        """Approve or decline a submitted renewal. Staff only.

        Args:
            request: The incoming HTTP request.
            pk: Renewal primary key.

        Returns:
            Response containing the decided renewal.

        Raises:
            PermissionDenied: If the caller is not campus staff.
        """
        user = cast(User, request.user)
        if not _is_staff(user):
            raise PermissionDenied("Only campus staff can review club renewals.")
        renewal = self.get_object()
        serializer = ClubRenewalReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        decided = review_club_renewal(
            user,
            renewal,
            decision=serializer.validated_data["decision"],
            comment=serializer.validated_data["comment"],
        )
        return Response(ClubRenewalSerializer(decided).data)


def _flag_param(params: Mapping[str, str], name: str) -> bool:
    """Read a yes or no query parameter such as ``following=1``.

    Args:
        params: The request's query parameters.
        name: The parameter name.

    Returns:
        True for "1", "true" or "yes" in any case, otherwise False.
    """
    return params.get(name, "").strip().lower() in {"1", "true", "yes"}


def _instant_param(params: Mapping[str, str], name: str) -> datetime | None:
    """Read a ``from`` or ``to`` bound: an ISO date, or a date and time with an optional offset.

    A bound without an offset is read in the campus time zone, ``settings.TIME_ZONE``.

    Args:
        params: The request's query parameters.
        name: The parameter name.

    Returns:
        An aware datetime, or None when the parameter is absent or blank.

    Raises:
        ValidationError: If the value is neither an ISO date nor an ISO date and time, or the
            instant lies outside the range the database can store.
    """
    raw = params.get(name, "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ZoneInfo(settings.TIME_ZONE))
        # Converting to UTC here reproduces the overflow the database adapter would raise later,
        # when the query runs, so a bound such as year 1 with an offset is refused as a bad request.
        parsed.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise ValidationError({name: "Use a date such as 2026-12-01, or a date and time."}) from exc
    return parsed


@extend_schema_view(
    list=extend_schema(
        parameters=[
            OpenApiParameter(
                name="tab",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                enum=["upcoming", "past", "mine"],
                description="Filter events by tab",
            ),
            OpenApiParameter(
                name="context",
                type=OpenApiTypes.UUID,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Filter events associated with LTI context",
            ),
            OpenApiParameter(
                name="organization",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Filter events of one organization, by its UUID or slug",
            ),
            OpenApiParameter(
                name="from",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Start of the range: a date, or a date and time with an offset",
            ),
            OpenApiParameter(
                name="to",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="End of the range, excluded: a date or a date and time",
            ),
            OpenApiParameter(
                name="following",
                type=OpenApiTypes.BOOL,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Only events of clubs the caller follows",
            ),
            OpenApiParameter(
                name="interested",
                type=OpenApiTypes.BOOL,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Only events the caller marked interested",
            ),
            OpenApiParameter(
                name="q",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Search titles, descriptions and locations; ranked on PostgreSQL",
            ),
        ]
    )
)
@method_decorator(ensure_csrf_cookie, name="dispatch")
class EventViewSet(ApiTokenReadMixin, viewsets.ModelViewSet):
    """List, retrieve, create, and manage campus events."""

    queryset = Event.objects.none()
    permission_classes = [IsAuthenticated]
    authentication_classes = [ApiTokenAuthentication, SessionAuthentication]
    api_token_scopes = {
        "list": ApiScope.READ_EVENTS,
        "retrieve": ApiScope.READ_EVENTS,
    }
    http_method_names = ["get", "post", "put", "patch", "head", "options"]
    filterset_fields = ["category", "audience", "status", "free_food"]
    search_fields = ["title", "description", "location"]
    ordering_fields = ["starts_at", "title", "ends_at"]
    ordering = ["starts_at"]
    throttle_scope = None

    def get_renderers(self) -> list[BaseRenderer]:
        """Use iCalendar and JSON renderers for ``calendar_ics``; defaults otherwise.

        Returns:
            List of instantiated DRF renderer objects for the current action.
        """
        if self.action == "calendar_ics":
            return [CalendarRenderer(), JSONRenderer()]
        return super().get_renderers()

    def get_queryset(self) -> QuerySet[Event]:
        """Return visible events annotated with active registration counts.

        Returns:
            QuerySet of visible Event instances.
        """
        if getattr(self, "swagger_fake_view", False):
            return Event.objects.none()
        user = cast(User, self.request.user)
        qs = visible_events_for(user).select_related(
            "organization__logo", "organization__cover", "series", "cover"
        )
        if self.is_token_request():
            # A token reads events of clubs only, the same events the webhooks announce.
            qs = qs.filter(organization__kind=Organization.Kind.CLUB)
        qs = qs.annotate(
            has_questions=Exists(EventQuestion.objects.filter(event_id=OuterRef("pk")))
        )
        context_param = self.request.query_params.get("context")
        if context_param and self.action != "associate_context":
            grant = grant_for_context(self.request, context_param)
            if not grant or not grant.context_id:
                raise PermissionDenied("Active launch grant for this context is required.")
            # The context narrows lists only. A detail lookup stays governed by visibility, so a
            # course event the viewer can see still opens under its context.
            if self.action == "list":
                qs = qs.filter(context_associations__context_id=grant.context_id)
        org_param = self.request.query_params.get("organization")
        if org_param:
            # A subquery keeps the visibility filter intact; an unknown value matches nothing. A
            # club's list also holds the events it co-hosts.
            club_ids = Organization.objects.filter(
                OrganizationViewSet._lookup_filter(org_param)
            ).values("pk")
            qs = qs.filter(
                Q(organization__in=club_ids)
                | Q(pk__in=EventHost.objects.filter(organization__in=club_ids).values("event_id"))
            )
        if self.action != "list":
            qs = qs.prefetch_related(self._hosts_prefetch())
        now = timezone.now()
        tab = self.request.query_params.get("tab")
        if tab == "upcoming":
            qs = qs.filter(ends_at__gte=now).order_by("starts_at", "id")
        elif tab == "past":
            qs = qs.filter(ends_at__lt=now).order_by("-ends_at", "-id")
        elif tab == "mine":
            if not getattr(user, "is_authenticated", False) or not isinstance(user, User):
                return Event.objects.none()
            qs = (
                qs.filter(
                    registrations__user=user,
                    registrations__status=Registration.Status.REGISTERED,
                )
                .distinct()
                .order_by("starts_at", "id")
            )
        if not getattr(user, "is_authenticated", False) or not isinstance(user, User):
            return with_active_registration_count(qs).annotate(
                viewer_registration_status=models.Value(
                    None, output_field=models.CharField(null=True)
                ),
                viewer_offer_expires_at=models.Value(
                    None, output_field=models.DateTimeField(null=True)
                ),
                viewer_is_officer=models.Value(False, output_field=models.BooleanField()),
                viewer_is_interested=models.Value(False, output_field=models.BooleanField()),
            )
        return with_viewer_state(
            with_active_registration_count(qs),
            user,
        )

    def filter_queryset(self, queryset: QuerySet[Any]) -> QuerySet[Any]:
        """Filter queryset and preserve tab default ordering when ?ordering= is omitted.

        The events list also narrows by date range, follows, interest and text. A text search
        orders by relevance unless the caller asked for an ordering.

        Args:
            queryset: Input event queryset.

        Returns:
            Filtered and ordered event queryset.
        """
        if self.action == "registrations":
            # The roster's ?status= filters registration rows. It must not reach the event filter.
            return queryset
        is_list = self.action == "list"
        if is_list:
            queryset = self._discovery_queryset(queryset)
        result = self._ordered_filter(queryset)
        if is_list and SEARCH_RANK in result.query.annotations and not self._has_ordering_param():
            return result.order_by(f"-{SEARCH_RANK}", "starts_at", "id")
        return result

    def _has_ordering_param(self) -> bool:
        """Return whether the caller passed ``?ordering=``.

        Returns:
            True when the query string names an ordering.
        """
        return bool(self.request.query_params.get("ordering"))

    def _ordered_filter(self, queryset: QuerySet[Any]) -> QuerySet[Any]:
        """Apply DRF's filters, with the tab's default ordering when no ordering was asked for.

        Args:
            queryset: Event queryset to filter.

        Returns:
            Filtered queryset.
        """
        tab = self.request.query_params.get("tab")
        if not self._has_ordering_param() and tab:
            original_ordering = self.ordering
            if tab == "past":
                self.ordering = ["-ends_at", "-id"]
            elif tab in ("upcoming", "mine"):
                self.ordering = ["starts_at", "id"]
            try:
                return super().filter_queryset(queryset)
            finally:
                self.ordering = original_ordering
        return super().filter_queryset(queryset)

    def _discovery_queryset(self, queryset: QuerySet[Any]) -> QuerySet[Any]:
        """Narrow the events list by the query parameters the student set.

        Supported: ``from`` and ``to``, a half-open range that keeps events running at ``from`` or
        starting before ``to``; ``following=1``, ``interested=1`` and ``q`` (text search of title,
        description and location). ``category`` is handled by the DRF filter backend. A date
        without a time means midnight in the campus time zone.

        Args:
            queryset: The visible-event queryset.

        Returns:
            The narrowed queryset.

        Raises:
            ValidationError: If ``from`` or ``to`` is not a date or a date and time.
        """
        user = cast(User, self.request.user)
        params = self.request.query_params
        queryset = discovery_events(
            queryset,
            user,
            starts_from=_instant_param(params, "from"),
            starts_before=_instant_param(params, "to"),
            following=_flag_param(params, "following"),
            interested=_flag_param(params, "interested"),
        )
        return text_search(
            queryset,
            params.get("q", ""),
            title_field="title",
            body_field="description",
            contains_fields=("location",),
        )

    @staticmethod
    def _hosts_prefetch() -> Prefetch:
        """Prefetch the co-hosting clubs of an event, for the detail payload.

        Returns:
            A prefetch of ``hosts`` with each club loaded.
        """
        return Prefetch("hosts", queryset=EventHost.objects.select_related("organization"))

    def _reloaded(self, event: Event) -> Event:
        """Reload an event with the list annotations after a write.

        Args:
            event: Event instance returned by a service.

        Returns:
            Event with active registration count annotated.
        """
        return with_viewer_state(
            with_active_registration_count(
                Event.objects.select_related(
                    "organization__logo", "organization__cover", "series", "cover"
                )
            ).prefetch_related(self._hosts_prefetch()),
            cast(User, self.request.user),
        ).get(pk=event.pk)

    def get_serializer_class(self) -> type:
        """Select serializer class based on the current action.

        Returns:
            Serializer class appropriate for the action.
        """
        if self.is_token_request():
            return PublicEventSerializer
        if self.action == "list":
            return EventListSerializer
        if self.action == "create":
            return EventCreateSerializer
        if self.action in ("update", "partial_update"):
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
            audience=data.get("audience"),
            event_timezone=data.get("timezone", "UTC"),
            location=data.get("location", ""),
            capacity=data.get("capacity"),
            waitlist_enabled=data.get("waitlist_enabled", False),
            waitlist_mode=data.get("waitlist_mode", Event.WaitlistMode.AUTO),
            offer_hours=data.get("offer_hours", 24),
            questions=data.get("questions", []),
            cover_id=data.get("cover_id"),
            online_url=data.get("online_url", ""),
            accessibility_notes=data.get("accessibility_notes", ""),
            free_food=data.get("free_food", False),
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

        Raises:
            PermissionDenied: If the event is a repeating date and the caller is neither staff
                nor an officer of the hosting club. A co-host's officers may not change a series.
        """
        user = cast(User, request.user)
        event = self.get_object()
        if event.series_id is not None and not can_manage_organization(user, event.organization):
            raise PermissionDenied("You cannot edit this event.")
        partial = kwargs.get("partial", False)
        serializer = self.get_serializer(event, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        changes = serializer.validated_data.copy()
        changes.pop("organization", None)
        updated = update_event(user, event, **changes)
        return Response(
            EventDetailSerializer(self._reloaded(updated), context={"request": request}).data
        )

    @extend_schema(request=EventRsvpRequestSerializer)
    @action(detail=True, methods=["post"])
    def rsvp(self, request: Request, pk: str | None = None) -> Response:
        """Register the caller as an attendee for the event, with answers to its questions.

        Args:
            request: The incoming HTTP request; body may carry ``answers``.
            pk: Event primary key.

        Returns:
            Response containing registration record.
        """
        user = cast(User, request.user)
        if not isinstance(request.data, dict):
            raise ValidationError("Expected a JSON object in request body.")
        body = EventRsvpRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        event = self.get_object()
        reg = register_for_event(event, user, answers=body.validated_data.get("answers"))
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
    def withdraw(self, request: Request, pk: str | None = None) -> Response:
        """Take an event waiting for review back to draft, so its officers can change it.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response containing the draft event.
        """
        user = cast(User, request.user)
        withdrawn = withdraw_event(user, self.get_object())
        return Response(
            EventDetailSerializer(self._reloaded(withdrawn), context={"request": request}).data
        )

    @extend_schema(responses=EventReviewQueueSerializer(many=True))
    @action(
        detail=False,
        methods=["get"],
        url_path="review-queue",
        filter_backends=[],
        pagination_class=None,
    )
    def review_queue(self, request: Request) -> Response:
        """List the events waiting for staff review, longest unchanged first (campus staff only).

        Args:
            request: The incoming HTTP request.

        Returns:
            Response containing the waiting events.

        Raises:
            PermissionDenied: If the caller is not campus staff.
        """
        if not cast(User, request.user).is_staff:
            raise PermissionDenied("Only campus staff can review events.")
        waiting = (
            Event.objects.filter(
                status=Event.Status.PENDING_REVIEW,
                organization__status=Organization.Status.ACTIVE,
            )
            .select_related("organization")
            .prefetch_related("hosts__organization")
            .order_by("updated_at", "pk")
        )
        return Response(
            EventReviewQueueSerializer(waiting, many=True, context={"request": request}).data
        )

    @extend_schema(request=EventReviewRequestSerializer, responses=EventDetailSerializer)
    @action(detail=True, methods=["post"])
    def review(self, request: Request, pk: str | None = None) -> Response:
        """Approve an event waiting for review, or send it back to its officers (campus staff only).

        Args:
            request: The incoming HTTP request, with ``decision`` and an optional ``comment``.
            pk: Event primary key.

        Returns:
            Response containing the event after the decision.

        Raises:
            PermissionDenied: If the caller is not campus staff.
        """
        user = cast(User, request.user)
        if not user.is_staff:
            raise PermissionDenied("Only campus staff can review events.")
        body = EventReviewRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        event = self.get_object()
        review_event(
            user,
            event,
            decision=body.validated_data["decision"],
            comment=body.validated_data["comment"],
            expected_updated_at=body.validated_data["expected_updated_at"],
        )
        return Response(
            EventDetailSerializer(self._reloaded(event), context={"request": request}).data
        )

    @extend_schema(request=EventCoHostRequestSerializer, responses=EventDetailSerializer)
    @action(
        detail=True,
        methods=["post", "delete"],
        url_path="co-hosts",
        http_method_names=["post", "delete", "options"],
        throttle_scope="cohost",
    )
    def co_hosts(self, request: Request, pk: str | None = None) -> Response:
        """Add a co-hosting club to an event, or remove one (the hosting club's officers only).

        Args:
            request: The incoming HTTP request, with the club as ``organization``.
            pk: Event primary key.

        Returns:
            Response containing the event with its updated co-hosts.
        """
        user = cast(User, request.user)
        event = self.get_object()
        body = EventCoHostRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        organization = body.validated_data["organization"]
        if request.method == "DELETE":
            remove_co_host(user, event, organization)
        else:
            add_co_host(user, event, organization)
        return Response(
            EventDetailSerializer(self._reloaded(event), context={"request": request}).data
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
        """Cancel the caller's registration, waitlist place or open offer for the event.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response containing cancelled registration record.

        Raises:
            NotFound: If caller has no live registration.
        """
        user = cast(User, request.user)
        event = self.get_object()
        reg = Registration.objects.filter(event=event, user=user).first()
        if reg is None or (
            reg.status == Registration.Status.CANCELLED and event.status != Event.Status.CANCELLED
        ):
            raise NotFound("No active RSVP found for this event.")
        cancelled = cancel_registration(user, reg)
        return Response(RegistrationSerializer(cancelled, context={"request": request}).data)

    @extend_schema(
        request=None,
        responses={status.HTTP_200_OK: InterestStateSerializer},
    )
    @action(
        detail=True,
        methods=["post", "delete"],
        http_method_names=["post", "delete", "options"],
    )
    def interest(self, request: Request, pk: str | None = None) -> Response:
        """Mark an event as interested, or clear the mark. This is a bookmark, not an RSVP.

        A repeated POST or DELETE changes nothing. DELETE works even when the event is no longer
        visible to the student, so the mark can always be cleared.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response with ``is_interested`` for the caller.
        """
        user = cast(User, request.user)
        if request.method == "DELETE":
            try:
                target = Event.objects.filter(pk=uuid.UUID(str(pk))).first()
            except ValueError:
                target = None
            if target is not None:
                clear_event_interest(user, target)
            return Response({"is_interested": False})
        mark_event_interest(user, self.get_object())
        return Response({"is_interested": True})

    @extend_schema(
        methods=["GET"],
        responses=EventFeedbackStateSerializer,
    )
    @extend_schema(
        methods=["PUT"],
        request=EventFeedbackWriteSerializer,
        responses=EventFeedbackStateSerializer,
    )
    @action(detail=True, methods=["get", "put"])
    def feedback(self, request: Request, pk: str | None = None) -> Response:
        """Read the signed-in student's feedback on an event, or send or change it.

        Only a student who checked in can send feedback, and only for 14 days after the event
        ends. They can do so even if the event is no longer open to them. For anyone else, an
        event they cannot see is not found. Feedback is not open to API tokens.

        Args:
            request: The incoming HTTP request; the PUT body is ``rating`` and ``comment``.
            pk: Event primary key.

        Returns:
            Whether the student can still send feedback, when that closes, and their rating and
            comment.
        """
        user = cast(User, request.user)
        try:
            event = self.get_object()
        except Http404:
            event = get_object_or_404(attended_events(user), pk=pk)
        if request.method == "PUT":
            _limit_action(request, self, "feedback")
            serializer = EventFeedbackWriteSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            data = serializer.validated_data
            save_feedback(user, event, rating=data["rating"], comment=data["comment"])
        return Response(EventFeedbackStateSerializer(feedback_status(user, event)).data)

    @extend_schema(responses=EventFeedbackSummarySerializer)
    @action(detail=True, methods=["get"], url_path="feedback-summary")
    def feedback_summary_view(self, request: Request, pk: str | None = None) -> Response:
        """Return the feedback summary, without names, to the officers and staff of the event.

        The results are live once the event has ended. Before that the request is refused, also
        when the end of a past event was moved into the future.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            The response count. From five responses, also the average, the distribution and the
            comments, which never name anyone.
        """
        user = cast(User, request.user)
        event = self.get_object()
        return Response(EventFeedbackSummarySerializer(feedback_summary(user, event)).data)

    @extend_schema(methods=["GET"], responses=EventQuestionSerializer(many=True))
    @extend_schema(
        methods=["POST"],
        request=EventQuestionWriteSerializer,
        responses={status.HTTP_201_CREATED: EventQuestionSerializer},
    )
    @action(
        detail=True,
        methods=["get", "post"],
        filter_backends=[],
        pagination_class=None,
    )
    def questions(self, request: Request, pk: str | None = None) -> Response:
        """List the RSVP questions, or add one (event managers only for the add).

        Once any attendee has answered, questions can be added but not changed or removed.

        Args:
            request: The incoming HTTP request; POST body is one question.
            pk: Event primary key.

        Returns:
            The questions in order, or the question just added.
        """
        user = cast(User, request.user)
        event = self.get_object()
        if request.method == "GET":
            return Response(EventQuestionSerializer(event.questions.all(), many=True).data)
        serializer = EventQuestionWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        question = add_event_question(
            user,
            event,
            kind=data["kind"],
            label=data["label"],
            help_text=data.get("help_text", ""),
            options=data.get("options", []),
            required=data.get("required", False),
        )
        return Response(EventQuestionSerializer(question).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        methods=["PATCH"],
        request=EventQuestionWriteSerializer,
        responses=EventQuestionSerializer,
    )
    @extend_schema(methods=["DELETE"], request=None, responses={status.HTTP_204_NO_CONTENT: None})
    @action(
        detail=True,
        methods=["patch", "delete"],
        url_path=r"questions/(?P<question_id>[0-9a-fA-F-]{36})",
        http_method_names=["patch", "delete", "options"],
    )
    def question(
        self,
        request: Request,
        pk: str | None = None,
        question_id: str | None = None,
    ) -> Response:
        """Change or remove one RSVP question (event managers only).

        Args:
            request: The incoming HTTP request; PATCH body holds the changed fields.
            pk: Event primary key.
            question_id: Question primary key.

        Returns:
            The changed question, or an empty 204 response after a removal.
        """
        user = cast(User, request.user)
        event = self.get_object()
        target = get_object_or_404(EventQuestion, pk=question_id, event=event)
        if request.method == "DELETE":
            delete_event_question(user, target)
            return Response(status=status.HTTP_204_NO_CONTENT)
        serializer = EventQuestionWriteSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updated = update_event_question(user, target, **serializer.validated_data)
        return Response(EventQuestionSerializer(updated).data)

    @action(detail=True, methods=["post"], url_path="claim-offer")
    def claim_offer_action(self, request: Request, pk: str | None = None) -> Response:
        """Claim the spot offered to the caller from the waitlist.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response containing the new registration.
        """
        user = cast(User, request.user)
        registration = claim_offer(user, self.get_object())
        return Response(RegistrationSerializer(registration, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="self-check-in", throttle_scope="checkin")
    def self_check_in_action(self, request: Request, pk: str | None = None) -> Response:
        """Self-check-in as an attendee using the event PIN or the room code on screen.

        Args:
            request: The incoming HTTP request; body carries ``pin`` or ``code``.
            pk: Event primary key.

        Returns:
            Response containing attendance record.
        """
        if not isinstance(request.data, dict):
            raise ValidationError("Expected a JSON object in request body.")
        user = cast(User, request.user)
        event = self.get_object()
        attendance = self_check_in(
            user,
            event,
            request.data.get("pin"),
            code=request.data.get("code"),
        )
        return Response(AttendanceSerializer(attendance, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="check-in")
    def check_in(self, request: Request, pk: str | None = None) -> Response:
        """Perform attendee check-in with a PIN, a scanned pass or an officer override.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response containing attendance record.

        Raises:
            ValidationError: If no credential is given, or a pass and a PIN are both sent.
            NotFound: If specified registration cannot be found.
        """
        if not isinstance(request.data, dict):
            raise ValidationError("Expected a JSON object in request body.")
        user = cast(User, request.user)
        pin = request.data.get("pin")
        pass_token = request.data.get("pass_token")
        if pin is not None and pass_token is not None:
            raise ValidationError("Send either a pass or a PIN, not both.")
        if pin is not None:
            # Only PIN guesses are rate limited; officer overrides below must not be throttled.
            _limit_action(request, self, "checkin")
            attendance = self_check_in(user, self.get_object(), pin)
            return Response(AttendanceSerializer(attendance, context={"request": request}).data)

        event = self.get_object()
        if pass_token is not None:
            attendance = check_in_with_pass(user, event, pass_token)
            return Response(AttendanceSerializer(attendance, context={"request": request}).data)
        reg_id = request.data.get("registration_id")
        user_id = request.data.get("user_id")
        if reg_id:
            reg = Registration.objects.filter(pk=reg_id, event=event).first()
        elif user_id:
            reg = Registration.objects.filter(
                user_id=user_id,
                event=event,
                status__in=(Registration.Status.REGISTERED, *Registration.WAITING_STATUSES),
            ).first()
        else:
            raise ValidationError("Either 'pin', 'registration_id', or 'user_id' is required.")
        if not reg:
            raise NotFound("Registration not found.")
        attendance = check_in_registration(user, reg)
        return Response(AttendanceSerializer(attendance, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="remove-registration")
    def remove_registration(self, request: Request, pk: str | None = None) -> Response:
        """Remove another person's registration, waitlist place or offer (event managers only).

        Args:
            request: The incoming HTTP request; body carries registration_id.
            pk: Event primary key.

        Returns:
            Response containing the cancelled registration.

        Raises:
            ValidationError: If registration_id is missing.
            NotFound: If the registration does not belong to this event.
        """
        if not isinstance(request.data, dict):
            raise ValidationError("Expected a JSON object in request body.")
        registration_id = request.data.get("registration_id")
        if not registration_id:
            raise ValidationError("registration_id is required.")
        user = cast(User, request.user)
        event = self.get_object()
        _require_event_manager(user, event)
        reg = Registration.objects.filter(pk=registration_id, event=event).first()
        if reg is None:
            raise NotFound("Registration not found.")
        cancelled = cancel_registration(user, reg)
        return Response(RegistrationSerializer(cancelled, context={"request": request}).data)

    @action(
        detail=True,
        methods=["post"],
        url_path="void-attendance",
        throttle_scope="attendance_correction",
    )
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

    @action(
        detail=True,
        methods=["post"],
        url_path="restore-attendance",
        throttle_scope="attendance_correction",
    )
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
        if not isinstance(request.data, dict):
            raise ValidationError("Expected a JSON object in request body.")
        registration_id = request.data.get("registration_id") or request.data.get("registrationId")
        attendance_id = request.data.get("attendance_id") or request.data.get("attendanceId")
        attendance = None
        if attendance_id:
            attendance = Attendance.objects.filter(
                pk=str(attendance_id), registration__event=event
            ).first()
        elif registration_id:
            attendance = Attendance.objects.filter(
                registration_id=str(registration_id), registration__event=event
            ).first()
        if attendance is None:
            raise NotFound("Attendance not found.")
        return attendance

    @extend_schema(responses=CheckInDisplaySerializer)
    @action(detail=True, methods=["get"], url_path="checkin-display")
    def checkin_display(self, request: Request, pk: str | None = None) -> Response:
        """Return the current room code, PIN and countdown for the officer's screen.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response with the code, the PIN and the seconds until the code rotates.
        """
        user = cast(User, request.user)
        display = current_checkin_display(user, self.get_object())
        return Response(CheckInDisplaySerializer(display).data)

    @extend_schema(responses=AttendeePassSerializer)
    @action(detail=True, methods=["get"], url_path="pass")
    def my_pass(self, request: Request, pk: str | None = None) -> Response:
        """Return the signed pass for the caller's registration to show at the door.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            Response with the pass token and its expiry.
        """
        user = cast(User, request.user)
        issued = pass_for_registration(user, self.get_object())
        return Response(AttendeePassSerializer(issued).data)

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

    @extend_schema(
        request={
            "application/json": {
                "type": "object",
                "properties": {"context": {"type": "string", "format": "uuid"}},
                "required": ["context"],
            }
        },
        responses={200: OpenApiTypes.OBJECT},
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
            ValidationError: If no context identifier is provided.
            PermissionDenied: If active elevated grant is missing or expired.
        """
        user = cast(User, request.user)
        event = get_object_or_404(
            visible_events_for(user).select_related("organization__logo", "organization__cover"),
            pk=pk,
        )
        self.check_object_permissions(request, event)
        if not isinstance(request.data, dict):
            raise ValidationError("Expected a JSON object in request body.")
        data_context = request.data.get("context")
        context_val = (
            data_context
            or request.query_params.get("context")
            or getattr(request, "lti_context", None)
            or getattr(request, "launch_context", None)
        )
        if not context_val:
            raise ValidationError("An active LTI context is required to associate.")

        context_id = getattr(context_val, "pk", context_val)
        grant = grant_for_context(request, context_id)
        now = timezone.now()
        if (
            not grant
            or not grant.elevated_role_expires_at
            or grant.elevated_role_expires_at <= now
            or not grant.context
        ):
            raise PermissionDenied("Active elevated permissions in this context are required.")

        associate_event(
            user,
            grant.context,
            event,
            launch_grant=grant,
            current_session_key=grant.session_key,
        )
        return Response(
            {"detail": "Event associated with context.", "context_id": str(grant.context.pk)},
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
        regs = event.registrations.all().select_related("user", "event__organization")
        regs = regs.prefetch_related(
            Prefetch(
                "answers",
                queryset=RegistrationAnswer.objects.select_related("question").order_by(
                    "question__sort", "question__created_at", "question__pk"
                ),
            )
        )
        wanted = request.query_params.get("status")
        if wanted is not None:
            statuses = {choice.value: choice for choice in Registration.Status}
            if wanted not in statuses:
                raise ValidationError("Unknown registration status.")
            regs = regs.filter(status=statuses[wanted])
        if wanted == Registration.Status.WAITLISTED:
            # Numbering in the database keeps the roster to one query, however long the queue.
            regs = regs.order_by("waitlisted_at", "pk").annotate(
                queue_position=Window(
                    expression=RowNumber(),
                    order_by=[F("waitlisted_at").asc(), F("pk").asc()],
                )
            )
        return Response(
            RosterRegistrationSerializer(regs, many=True, context={"request": request}).data
        )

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

    @extend_schema(responses={(200, "text/calendar"): bytes})
    @action(
        detail=True,
        methods=["get"],
        url_path="calendar.ics",
        renderer_classes=[CalendarRenderer, JSONRenderer],
    )
    def calendar_ics(self, request: Request, pk: str | None = None) -> HttpResponse:
        """Return a single event serialized as an iCalendar (.ics) attachment.

        Args:
            request: The incoming HTTP request.
            pk: Event primary key.

        Returns:
            HttpResponse with RFC 5545 iCalendar payload and attachment headers.
        """
        event = self.get_object()
        ics_bytes = event_calendar(event)
        response = HttpResponse(ics_bytes, content_type="text/calendar; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="event-{event.pk}.ics"'
        response["Cache-Control"] = "private, no-cache, no-store, must-revalidate"
        return response


def _series_scope(request: Request) -> tuple[str, uuid.UUID | None]:
    """Read the ``scope`` and ``occurrence`` query parameters of a series change.

    Args:
        request: The incoming request.

    Returns:
        The scope, and the date the change starts from (None for the all-events scope).

    Raises:
        ValidationError: If the scope is unknown, or the date is missing, malformed or unexpected.
    """
    scope = request.query_params.get("scope", "")
    if scope not in SERIES_SCOPES:
        raise ValidationError({"scope": "Choose this event, this and following, or all events."})
    raw = request.query_params.get("occurrence", "")
    if scope == SERIES_SCOPE_ALL:
        if raw:
            raise ValidationError({"occurrence": "The all-events scope does not take a date."})
        return scope, None
    try:
        return scope, uuid.UUID(raw)
    except ValueError:
        raise ValidationError({"occurrence": "Choose the date this change starts from."}) from None


def _refuse_unlisted_fields(body: Mapping[str, Any], allowed: tuple[str, ...]) -> None:
    """Refuse request fields that the current scope does not change.

    Args:
        body: Parsed request body.
        allowed: Field names the scope accepts.

    Raises:
        ValidationError: Naming each field the scope does not accept.
    """
    unexpected = [key for key in body if key not in allowed]
    if unexpected:
        raise ValidationError(
            {key: "This field does not change for this scope." for key in unexpected}
        )


_SERIES_SCOPE_PARAMETERS = [
    OpenApiParameter(
        "scope",
        OpenApiTypes.STR,
        enum=["this", "following", "all"],
        description=(
            "this: one date. following: this date and later ones. all: every upcoming date."
        ),
    ),
    OpenApiParameter(
        "occurrence",
        OpenApiTypes.UUID,
        required=False,
        description="Event id of the date the change starts from. Not used with scope=all.",
    ),
]


class EventSeriesViewSet(
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Create, read and change repeating events. Only managers of the hosting club may use them.

    A series the caller cannot manage gets the same 404 as a missing one, so a reply never shows
    that it exists.
    """

    queryset = EventSeries.objects.none()
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self) -> QuerySet[EventSeries]:
        """Return the series the caller may manage, with their club loaded.

        Returns:
            Every series for campus staff, and the series of their own clubs for officers.
        """
        if getattr(self, "swagger_fake_view", False):
            return EventSeries.objects.none()
        user = cast(User, self.request.user)
        queryset = EventSeries.objects.select_related("organization")
        if user.is_staff:
            return queryset
        return queryset.filter(organization_id__in=officer_organization_ids(user))

    def get_serializer_class(self) -> type:
        """Select the serializer for the current action.

        Returns:
            The serializer class used for the request or the response.
        """
        if self.action == "create":
            return EventSeriesWriteSerializer
        if self.action == "partial_update":
            return EventSeriesTemplateSerializer
        return EventSeriesDetailSerializer

    def _series_response(
        self, series: EventSeries, status_code: int = status.HTTP_200_OK
    ) -> Response:
        """Serialize a series for its managers.

        Args:
            series: The series to return.
            status_code: HTTP status to send.

        Returns:
            The response.
        """
        return Response(
            EventSeriesDetailSerializer(series, context={"request": self.request}).data,
            status=status_code,
        )

    def _event_response(self, event: Event) -> Response:
        """Serialize one date with the viewer's annotations, as the event endpoints do.

        Args:
            event: The date that was changed.

        Returns:
            The response.
        """
        reloaded = with_viewer_state(
            with_active_registration_count(
                Event.objects.select_related("organization", "series", "cover")
            ),
            cast(User, self.request.user),
        ).get(pk=event.pk)
        return Response(EventDetailSerializer(reloaded, context={"request": self.request}).data)

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Create a repeating event and its first dates, as drafts.

        Args:
            request: The incoming HTTP request.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Returns:
            The new series, with status 201.
        """
        user = cast(User, request.user)
        serializer = EventSeriesWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        series = create_event_series(
            user,
            data["organization"],
            rrule=data["rrule"],
            starts_at=data["starts_at"],
            ends_at=data["ends_at"],
            title=data["title"],
            event_timezone=data["timezone"],
            description=data["description"],
            category=data["category"],
            audience=data["audience"],
            location=data["location"],
            capacity=data["capacity"],
            waitlist_enabled=data["waitlist_enabled"],
            waitlist_mode=data["waitlist_mode"],
            offer_hours=data["offer_hours"],
            cover_id=data["cover_id"],
            online_url=data["online_url"],
            accessibility_notes=data["accessibility_notes"],
            free_food=data["free_food"],
        )
        return self._series_response(series, status.HTTP_201_CREATED)

    def retrieve(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Return a series to a manager of its club.

        Args:
            request: The incoming HTTP request.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Returns:
            The series.
        """
        return self._series_response(self.get_object())

    @extend_schema(
        parameters=_SERIES_SCOPE_PARAMETERS,
        request=EventSeriesTemplateSerializer,
        responses={200: EventSeriesDetailSerializer, 201: OpenApiTypes.OBJECT},
    )
    def partial_update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Change a series for one date, this and later dates, or every upcoming date.

        The fields accepted depend on ``scope``. Anything else is refused.

        Args:
            request: The incoming HTTP request.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Returns:
            The changed date for ``this``, or the series (the new one for ``following``).
        """
        user = cast(User, request.user)
        # The lookup comes before the scope and body are read, so a non-manager gets 404 whatever
        # they hold, and never a 400 that shows the series exists.
        series = self.get_object()
        scope, occurrence_id = _series_scope(request)
        body = request.data
        if not isinstance(body, dict):
            raise ValidationError("Expected a JSON object in request body.")
        if scope == SERIES_SCOPE_THIS:
            _refuse_unlisted_fields(body, SERIES_OCCURRENCE_FIELDS)
            occurrence_serializer = EventSeriesOccurrenceSerializer(data=body, partial=True)
            occurrence_serializer.is_valid(raise_exception=True)
            changed = update_event_series_occurrence(
                user, series, occurrence_id, **occurrence_serializer.validated_data
            )
            return self._event_response(changed)
        if scope == SERIES_SCOPE_FOLLOWING:
            _refuse_unlisted_fields(body, SERIES_SCHEDULE_FIELDS)
            schedule = EventSeriesScheduleSerializer(data=body, partial=True)
            schedule.is_valid(raise_exception=True)
            values = schedule.validated_data
            new_series = split_event_series(
                user,
                series,
                occurrence_id,
                rrule=values.get("rrule"),
                starts_at=values.get("starts_at"),
                ends_at=values.get("ends_at"),
                event_timezone=values.get("timezone"),
            )
            return self._series_response(new_series)
        _refuse_unlisted_fields(body, SERIES_TEMPLATE_API_FIELDS)
        template = EventSeriesTemplateSerializer(series, data=body, partial=True)
        template.is_valid(raise_exception=True)
        return self._series_response(
            update_event_series_template(user, series, **template.validated_data)
        )

    @extend_schema(
        parameters=_SERIES_SCOPE_PARAMETERS,
        request=None,
        responses=EventSeriesDetailSerializer,
    )
    @action(detail=True, methods=["post"])
    def cancel(self, request: Request, pk: str | None = None) -> Response:
        """Cancel one date, this date and later ones, or the whole series.

        Args:
            request: The incoming HTTP request.
            pk: Series primary key.

        Returns:
            The series after the cancel.
        """
        user = cast(User, request.user)
        series = self.get_object()
        scope, occurrence_id = _series_scope(request)
        return self._series_response(
            cancel_event_series(user, series, scope=scope, occurrence_id=occurrence_id)
        )

    @extend_schema(request=None, responses=EventSeriesDetailSerializer)
    @action(detail=True, methods=["post"])
    def publish(self, request: Request, pk: str | None = None) -> Response:
        """Publish a series: its upcoming draft dates go live, and members hear about it once.

        Args:
            request: The incoming HTTP request.
            pk: Series primary key.

        Returns:
            The published series.
        """
        user = cast(User, request.user)
        return self._series_response(publish_event_series(user, self.get_object()))


class ContentReportViewSet(viewsets.GenericViewSet):
    """File a report on an update, event or club, and for campus staff: the queue and resolution.

    Anything the caller cannot see gets the same 404 as a missing item, so a reply never shows
    whether hidden content exists.
    """

    queryset = ContentReport.objects.none()
    permission_classes = [IsAuthenticated]
    # The queue is one capped list, so it is neither paginated nor filtered by query string.
    pagination_class = None
    filter_backends: list[Any] = []
    http_method_names = ["get", "post", "head", "options"]
    lookup_value_regex = r"[0-9a-fA-F-]{36}"
    # ``ContentReportThrottle`` reads this attribute, so the staff queue is not counted against it.
    content_report_scope = "content_report"

    def get_throttles(self) -> list[BaseThrottle]:
        """Add the per-account budget for filing reports. Other actions keep the default throttles.

        Returns:
            The throttles for this request.
        """
        throttles = super().get_throttles()
        if self.action == "create":
            throttles.append(ContentReportThrottle())
        return throttles

    @extend_schema(
        request=ContentReportCreateSerializer,
        responses={201: ContentReportSerializer},
    )
    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """File a report. One open report per member and item; a third one hides an update.

        Args:
            request: The incoming HTTP request.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Returns:
            Response containing the new report, with status 201.
        """
        user = cast(User, request.user)
        serializer = ContentReportCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        report = report_content(
            user,
            data["target_type"],
            data["target_id"],
            reason=data["reason"],
            details=data["details"],
        )
        return Response(
            ContentReportSerializer(report).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(responses=ContentReportQueueItemSerializer(many=True))
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """List reported items that have open reports, for campus staff.

        Args:
            request: The incoming HTTP request.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Returns:
            Response containing one entry per reported item, newest report first.
        """
        queue = open_report_queue(cast(User, request.user))
        return Response(ContentReportQueueItemSerializer(queue, many=True).data)

    @extend_schema(
        request=ContentReportResolveSerializer,
        responses={200: ContentReportResolvedSerializer},
    )
    @action(detail=True, methods=["post"])
    def resolve(self, request: Request, pk: str | None = None) -> Response:
        """Resolve every open report on the item of this report (campus staff only).

        Args:
            request: The incoming HTTP request; body carries ``action`` and an optional ``note``.
            pk: The newest open report on the item, as the queue shows it.

        Returns:
            Response with the number of reports resolved.
        """
        user = cast(User, request.user)
        if not user.is_staff:
            raise PermissionDenied("Only campus staff can review reports.")
        report = get_object_or_404(ContentReport, pk=pk)
        serializer = ContentReportResolveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        resolved = resolve_content_reports(
            user,
            report,
            action=data["action"],
            note=data["note"],
        )
        return Response({"resolved": resolved})


class DeepLinkUnavailable(APIException):
    """Deep Linking cannot sign a response until the server is configured for it."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = (
        "Deep Linking is not configured on this server. The operator must check engage_doctor."
    )
    default_code = "deep_link_unavailable"


@extend_schema_view(
    retrieve=extend_schema(
        summary="Retrieve deep link session metadata",
        parameters=[
            OpenApiParameter(
                name="id",
                type=OpenApiTypes.UUID,
                location=OpenApiParameter.PATH,
                description="Deep link session UUID",
            ),
        ],
        responses={200: DeepLinkSessionSerializer},
    ),
    candidates=extend_schema(
        summary="List selectable candidate organizations or events",
        parameters=[
            OpenApiParameter(
                name="id",
                type=OpenApiTypes.UUID,
                location=OpenApiParameter.PATH,
                description="Deep link session UUID",
            ),
            OpenApiParameter(
                name="type",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Candidate type: 'org' (default) or 'event'",
                enum=["org", "event"],
            ),
            OpenApiParameter(
                name="search",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Search query filter",
            ),
        ],
        responses={200: DeepLinkCandidateSerializer(many=True)},
    ),
    respond=extend_schema(
        summary="Submit item selection and sign deep linking response",
        parameters=[
            OpenApiParameter(
                name="id",
                type=OpenApiTypes.UUID,
                location=OpenApiParameter.PATH,
                description="Deep link session UUID",
            ),
        ],
        request=DeepLinkRespondRequestSerializer,
        responses={200: DeepLinkRespondResponseSerializer},
    ),
)
class DeepLinkViewSet(viewsets.GenericViewSet):
    """Viewset for LTI Deep Linking 2.0 item picker and response submission.

    Two callers reach it. The top-level picker uses the browser session. The framed picker
    (stage 7.6) sends the ``X-Engage-Deep-Link`` token instead and may use ``pk="current"``. The
    token authenticates only on this viewset and writes no cookie.
    """

    queryset = DeepLinkSession.objects.none()
    # The token goes first: the iframe may carry an Engage session cookie (same-site deployments),
    # and a session winning would ignore the token and 404 the "current" alias. Without the header
    # the token authenticator yields None and offers no challenge, so anonymous callers still get
    # the session scheme's 403.
    authentication_classes = [DeepLinkTokenAuthentication, SessionAuthentication]
    permission_classes = [IsAuthenticated]
    serializer_class = DeepLinkSessionSerializer
    lookup_field = "pk"

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        """Set the CSRF cookie for session callers only, then run the usual DRF checks.

        Args:
            request: The DRF request.
            *args: Positional arguments passed to the handler.
            **kwargs: Keyword arguments passed to the handler.
        """
        super().initial(request, *args, **kwargs)
        if not isinstance(request.auth, DeepLinkSession):
            get_token(request._request)

    def _token_session(self) -> DeepLinkSession | None:
        """Return the framed session the request authenticated with, if any."""
        auth = self.request.auth
        return auth if isinstance(auth, DeepLinkSession) else None

    def _viewer(self) -> Any:  # noqa: ANN401
        """Return the user whose visibility rules apply to candidates and selections."""
        token_session = self._token_session()
        if token_session is None:
            return self.request.user
        if token_session.user is None:
            return AnonymousUser()
        # The framed picker never ran the OAuth step, so it must not widen what the identity
        # can see: an Engage staff user is treated as an ordinary member here. The copy is
        # never saved; it keeps the pk so membership checks still match.
        viewer = copy.copy(token_session.user)
        viewer.is_staff = False
        viewer.is_superuser = False
        return viewer

    def _get_valid_session(self, pk: str | uuid.UUID) -> DeepLinkSession:
        token_session = self._token_session()
        if token_session is not None:
            # A token reaches only its own session, by id or by the "current" alias.
            if str(pk) not in ("current", str(token_session.pk)):
                raise Http404("Deep link session not found.")
            return token_session
        user = cast(User, self.request.user)
        try:
            session_uuid = pk if isinstance(pk, uuid.UUID) else uuid.UUID(str(pk))
        except (ValueError, TypeError, AttributeError):
            raise Http404("Deep link session not found.") from None

        session = (
            DeepLinkSession.objects.select_related("context", "registration", "deployment")
            .filter(pk=session_uuid, user=user)
            .first()
        )
        if session is None or session.is_consumed or session.is_expired:
            raise Http404("Deep link session is invalid, expired, or already consumed.")
        if session.context:
            grant = grant_for_context(self.request, session.context.id)
            now = timezone.now()
            if (
                grant is None
                or not has_elevated_role(grant)
                or grant.elevated_role_expires_at is None
                or grant.elevated_role_expires_at <= now
            ):
                raise PermissionDenied("An active elevated LTI launch grant is required.")
        return session

    def retrieve(self, request: Request, pk: str | None = None) -> Response:
        """Retrieve deep link session details."""
        session = self._get_valid_session(pk or "")
        ctx_data = None
        if session.context:
            ctx_data = {
                "id": session.context.id,
                "title": session.context.title,
                "label": session.context.label,
            }
        data = {
            "id": session.id,
            "context": ctx_data,
            "accept_multiple": session.accept_multiple,
            "can_create_lineitem": can_create_lineitem_for_session(session),
            "expires_at": session.expires_at,
        }
        return Response(DeepLinkSessionSerializer(data).data)

    @action(detail=True, methods=["get"])
    def candidates(self, request: Request, pk: str | None = None) -> Response:
        """List candidate organizations or events for deep link selection."""
        self._get_valid_session(pk or "")
        user = self._viewer()
        cand_type = request.query_params.get("type", "org")
        search = (request.query_params.get("search") or "").strip()

        if cand_type == "org":
            qs = visible_organizations_for(user)
            if search:
                qs = qs.filter(
                    Q(name__icontains=search)
                    | Q(tagline__icontains=search)
                    | Q(slug__icontains=search)
                )
            qs = qs.order_by("name")
            page = self.paginate_queryset(qs)
            candidates_list = [
                {
                    "id": org.id,
                    "type": "org",
                    "title": org.name,
                    "text": org.tagline or (org.description[:200] if org.description else ""),
                    "category": org.category,
                    "kind": (
                        "course_space" if org.kind == Organization.Kind.COURSE_SPACE else "club"
                    ),
                    "slug": org.slug,
                }
                for org in (page if page is not None else qs)
            ]
            if page is not None:
                return self.get_paginated_response(candidates_list)
            return Response(candidates_list)

        if cand_type == "event":
            # Only published events can join a course, so the picker offers only those.
            events_qs = visible_events_for(user).filter(status=Event.Status.PUBLISHED)
            events_qs = events_qs.select_related("organization__logo", "organization__cover")
            if search:
                events_qs = events_qs.filter(
                    Q(title__icontains=search)
                    | Q(description__icontains=search)
                    | Q(organization__name__icontains=search)
                )
            events_qs = events_qs.order_by("-created_at")
            page = self.paginate_queryset(cast(Any, events_qs))
            event_items = (
                cast(list[Event], page) if page is not None else list(cast(Any, events_qs))
            )
            candidates_list = [
                {
                    "id": event.id,
                    "type": "event",
                    "title": event.title,
                    "text": f"{local_start(event)} | {event.organization.name}",
                    "organization_name": event.organization.name,
                    "kind": (
                        "course_space"
                        if event.organization.kind == Organization.Kind.COURSE_SPACE
                        else "club"
                    ),
                }
                for event in event_items
            ]
            if page is not None:
                return self.get_paginated_response(candidates_list)
            return Response(candidates_list)

        raise ValidationError({"type": ["Parameter 'type' must be 'org' or 'event'."]})

    @action(detail=True, methods=["post"])
    def respond(self, request: Request, pk: str | None = None) -> Response:
        """Process item selection, create course associations, and sign response JWT."""
        serializer = DeepLinkRespondRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        items = serializer.validated_data["items"]
        create_line_item = bool(serializer.validated_data.get("create_line_item", False))
        token_session = self._token_session()
        viewer = self._viewer()
        user = cast(User, viewer)

        if token_session is not None:
            session_uuid = self._get_valid_session(pk or "").pk
        else:
            try:
                session_uuid = pk if isinstance(pk, uuid.UUID) else uuid.UUID(str(pk))
            except (ValueError, TypeError, AttributeError):
                raise Http404("Deep link session not found.") from None

        with transaction.atomic():
            locked = DeepLinkSession.objects.select_for_update(of=("self",)).select_related(
                "context", "registration", "deployment"
            )
            if token_session is not None:
                session = locked.filter(pk=session_uuid, framed=True).first()
            else:
                session = locked.filter(pk=session_uuid, user=cast(User, request.user)).first()
            if session is None or session.is_consumed or session.is_expired:
                raise Http404("Deep link session is invalid, expired, or already consumed.")

            # A framed session has no browser session to hold a launch grant. Its elevated
            # authority was checked when the signed launch was validated (learners are rejected).
            if session.context and token_session is None:
                grant = grant_for_context(request, session.context.id)
                now = timezone.now()
                if (
                    grant is None
                    or not has_elevated_role(grant)
                    or grant.elevated_role_expires_at is None
                    or grant.elevated_role_expires_at <= now
                ):
                    raise PermissionDenied("An active elevated LTI launch grant is required.")

            if not session.accept_multiple and len(items) > 1:
                raise ValidationError({"items": ["Only a single item may be selected."]})

            validated_items: list[tuple[str, Organization | Event]] = []
            for item in items:
                item_type = item["type"]
                item_id = item["id"]
                if item_type == "org":
                    org = visible_organizations_for(user).filter(pk=item_id).first()
                    if org is None:
                        raise PermissionDenied(f"Organization {item_id} is not visible.")
                    validated_items.append(("org", org))
                elif item_type == "event":
                    ev = (
                        visible_events_for(user)
                        .select_related("organization__logo", "organization__cover")
                        .filter(pk=item_id, status=Event.Status.PUBLISHED)
                        .first()
                    )
                    if ev is None:
                        raise PermissionDenied(f"Event {item_id} is not visible.")
                    validated_items.append(("event", ev))

            if create_line_item:
                if not can_create_lineitem_for_session(session):
                    raise ValidationError(
                        {
                            "create_line_item": [
                                "Gradebook line item creation is not enabled for this session."
                            ]
                        }
                    )
                if len(validated_items) != 1 or validated_items[0][0] != "event":
                    raise ValidationError(
                        {
                            "create_line_item": [
                                "A gradebook line item can only be created for one selected event."
                            ]
                        }
                    )

            if session.context and session.user is not None:
                for item_type, obj in validated_items:
                    if item_type == "org":
                        associate_organization(
                            user,
                            session.context,
                            cast(Organization, obj),
                            deep_link_session=session,
                        )
                    elif item_type == "event":
                        associate_event(
                            user,
                            session.context,
                            cast(Event, obj),
                            deep_link_session=session,
                        )

            if create_line_item and session.context is not None:
                selected_event = cast(Event, validated_items[0][1])
                upsert_event_line_item_intent(
                    event=selected_event,
                    context=session.context,
                    created_by=session.user,
                )

            content_items = []
            for item_type, obj in validated_items:
                if item_type == "org":
                    org_obj = cast(Organization, obj)
                    content_items.append(
                        {
                            "title": org_obj.name,
                            "text": org_obj.tagline or "",
                            "target": f"org:{org_obj.id}",
                        }
                    )
                elif item_type == "event":
                    ev_obj = cast(Event, obj)
                    item_payload: dict[str, Any] = {
                        "title": ev_obj.title,
                        "text": ev_obj.organization.name,
                        "target": f"event:{ev_obj.id}",
                    }
                    if create_line_item:
                        item_payload["line_item"] = {
                            "scoreMaximum": 1.0,
                            "label": ev_obj.title[:255],
                            "resourceId": f"engage:event:{ev_obj.id}",
                            "tag": "attendance",
                        }
                    content_items.append(item_payload)

            try:
                signed_jwt = sign_deep_linking_response(session, content_items)
            except (DeepLinkNotConfiguredError, MissingToolKeyError) as exc:
                # Raised inside the atomic block, so the associations above roll back too.
                logger.error("Deep Linking response not signed: %s", exc)
                raise DeepLinkUnavailable() from exc
            session.consumed_at = timezone.now()
            session.signed_jwt = signed_jwt
            session.save(update_fields=["consumed_at", "signed_jwt"])
            return Response(
                {"form_action": session.return_url, "jwt": signed_jwt},
                status=status.HTTP_200_OK,
            )


class ImportStaffMixin(APIView):
    """Refuse everyone but campus staff, also while ``DEBUG`` is on."""

    permission_classes = [IsAuthenticated]

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        """Check the account before anything else happens.

        Args:
            request: The incoming HTTP request.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Raises:
            PermissionDenied: If the caller is not campus staff.
        """
        super().initial(request, *args, **kwargs)
        if not is_import_staff(cast(User, request.user)):
            raise PermissionDenied("Only campus staff can import data.")


class ImportRowPagination(PageNumberPagination):
    """Pages of rows that fit on a screen."""

    page_size = 50


class ImportBatchViewSet(
    ImportStaffMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Imports: upload a file, choose its columns, review the rows, then apply or cancel."""

    queryset = ImportBatch.objects.select_related(
        "login_provider", "lti_registration", "created_by"
    ).order_by("-created_at", "id")
    serializer_class = ImportBatchSerializer
    filter_backends: list[Any] = []
    lookup_value_regex = r"[0-9a-fA-F-]{36}"
    # Only an upload is counted, by the handler itself.
    throttle_scope = None

    def _respond(self, batch: ImportBatch, http_status: int = status.HTTP_200_OK) -> Response:
        """Serialize an import as it is now."""
        fresh = self.get_queryset().get(pk=batch.pk)
        return Response(ImportBatchSerializer(fresh).data, status=http_status)

    @extend_schema(
        request={"multipart/form-data": ImportBatchCreateSerializer},
        responses={status.HTTP_201_CREATED: ImportBatchSerializer},
    )
    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Store a CSV or XLSX file. A background job then reads its columns.

        Args:
            request: Multipart request with the file, its kind and the system it comes from.
            *args: Variable arguments.
            **kwargs: Keyword arguments.

        Returns:
            Response containing the new import, or 413 when the file is too large.
        """
        _limit_action(request, self, "imports")
        declared = request.META.get("CONTENT_LENGTH", "")
        if declared.isdigit() and int(declared) > IMPORT_MAX_BYTES + _MULTIPART_OVERHEAD_BYTES:
            return Response(
                {"detail": "This file is over 5 MB. Split it into smaller files."},
                status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
        serializer = ImportBatchCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        batch = create_batch(
            cast(User, request.user),
            kind=data["kind"],
            upload=data["file"],
            source_key=data["source_key"],
            source_label=data["source_label"],
            login_provider=data.get("login_provider_id"),
            lti_registration=data.get("lti_registration_id"),
        )
        return self._respond(batch, status.HTTP_201_CREATED)

    @extend_schema(request=ImportMappingSerializer, responses=ImportBatchSerializer)
    @action(detail=True, methods=["put"])
    def mapping(self, request: Request, pk: str | None = None) -> Response:
        """Set which column is which field. A background job then checks the rows.

        Args:
            request: The incoming HTTP request; the body carries ``mapping``.
            pk: The import.

        Returns:
            Response containing the import.
        """
        serializer = ImportMappingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        batch = set_mapping(
            cast(User, request.user), self.get_object(), serializer.validated_data["mapping"]
        )
        return self._respond(batch)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="action",
                type=str,
                enum=list(ImportRow.Action.values),
                location=OpenApiParameter.QUERY,
                required=False,
                description="Only rows with this result.",
            ),
            OpenApiParameter(
                name="remarks",
                type=OpenApiTypes.BOOL,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Only the rows that ``counts.remarks`` counts.",
            ),
            OpenApiParameter(
                name="waiting",
                type=OpenApiTypes.BOOL,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Only rows that are not errors and not applied yet.",
            ),
        ],
        responses=ImportRowSerializer(many=True),
    )
    @action(detail=True, methods=["get"], pagination_class=ImportRowPagination)
    def rows(self, request: Request, pk: str | None = None) -> Response:
        """List the rows of an import, in the order of the file.

        Args:
            request: The incoming HTTP request.
            pk: The import.

        Returns:
            Response containing one page of rows.
        """
        batch = self.get_object()
        rows = batch.rows.order_by("row_number")
        wanted = request.query_params.get("action")
        if wanted:
            rows = rows.filter(action=wanted)
        if _flag_param(request.query_params, "remarks"):
            rows = rows_with_remarks(rows)
        if _flag_param(request.query_params, "waiting"):
            rows = waiting_rows(rows)
        page = cast(list[ImportRow], self.paginate_queryset(rows))
        context = {"matches": matches_of(batch, page)}
        return self.get_paginated_response(
            ImportRowSerializer(page, many=True, context=context).data
        )

    @extend_schema(
        request=ImportApplySerializer,
        responses={status.HTTP_202_ACCEPTED: ImportBatchSerializer},
    )
    @action(detail=True, methods=["post"])
    def apply(self, request: Request, pk: str | None = None) -> Response:
        """Import the checked rows, or the rest of them after a failure, in a background job.

        Args:
            request: The incoming HTTP request; the body carries ``validated_at``.
            pk: The import.

        Returns:
            Response containing the import, with status 202.
        """
        serializer = ImportApplySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        batch = apply_batch(
            cast(User, request.user),
            self.get_object(),
            validated_at=serializer.validated_data["validated_at"],
        )
        return self._respond(batch, status.HTTP_202_ACCEPTED)

    @extend_schema(request=None, responses=ImportBatchSerializer)
    @action(detail=True, methods=["post"])
    def cancel(self, request: Request, pk: str | None = None) -> Response:
        """Stop an import that has not started writing, and delete its file.

        Args:
            request: The incoming HTTP request.
            pk: The import.

        Returns:
            Response containing the import.
        """
        return self._respond(cancel_batch(cast(User, request.user), self.get_object()))

    @extend_schema(request=None, responses={status.HTTP_202_ACCEPTED: ImportBatchSerializer})
    @action(detail=True, methods=["post"])
    def reread(self, request: Request, pk: str | None = None) -> Response:
        """Try again to read a file whose columns were never read.

        Args:
            request: The incoming HTTP request.
            pk: The import.

        Returns:
            Response containing the import, with status 202.
        """
        batch = read_again(cast(User, request.user), self.get_object())
        return self._respond(batch, status.HTTP_202_ACCEPTED)

    @extend_schema(responses=ImportChoicesSerializer)
    @action(detail=False, methods=["get"], pagination_class=None)
    def choices(self, request: Request) -> Response:
        """List what staff can choose: kinds of file with their fields, sources and sign-ins.

        Args:
            request: The incoming HTTP request.

        Returns:
            Response containing the choices.
        """
        return Response(
            ImportChoicesSerializer(
                {
                    "kinds": [
                        {
                            "kind": kind,
                            "columns": [
                                {"name": name, "required": required}
                                for name, required in import_fields(kind).items()
                            ],
                        }
                        for kind in KINDS
                    ],
                    "sources": import_sources(),
                    "login_providers": LoginProvider.objects.filter(enabled=True).order_by("name"),
                    "lti_registrations": LTIRegistration.objects.filter(enabled=True).order_by(
                        "issuer", "client_id"
                    ),
                    "campus_time_zone": settings.TIME_ZONE,
                }
            ).data
        )


class ImportedSeatViewSet(ImportStaffMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    """Officer seats from imported files. Each one waits until campus staff approve it."""

    queryset = ImportedSeat.objects.select_related(
        "membership__organization__logo", "membership__user", "term"
    ).order_by("membership__organization__name", "membership__user__display_name", "pk")
    serializer_class = ImportedSeatSerializer
    filter_backends: list[Any] = []

    def get_queryset(self) -> QuerySet[ImportedSeat]:
        """Return the seats that wait for a decision."""
        return super().get_queryset().filter(outcome=ImportedSeat.Outcome.PENDING)

    @extend_schema(
        request=ImportSeatDecisionSerializer, responses=ImportedSeatSerializer(many=True)
    )
    @action(detail=False, methods=["post"], pagination_class=None)
    def decide(self, request: Request) -> Response:
        """Approve or decline seats. One that cannot be given is skipped, with the reason.

        Args:
            request: The incoming HTTP request; the body carries ``seat_ids`` and ``approve``.

        Returns:
            Response containing the seats as they are now.
        """
        serializer = ImportSeatDecisionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        decide_seats(cast(User, request.user), data["seat_ids"], approve=data["approve"])
        seats = super().get_queryset().filter(pk__in=data["seat_ids"])
        return Response(ImportedSeatSerializer(seats, many=True).data)


class ImportErrorsView(ImportStaffMixin):
    """The problems of an import as a file, for the person who made the original."""

    renderer_classes = [ReportCsvRenderer]

    @extend_schema(responses={(status.HTTP_200_OK, "text/csv"): OpenApiTypes.STR})
    def get(self, request: Request, batch_id: uuid.UUID) -> Response:
        """Return every problem and remark about the rows as CSV.

        Args:
            request: The incoming HTTP request.
            batch_id: The import.

        Returns:
            CSV with one line for each problem.
        """
        batch = get_object_or_404(ImportBatch, pk=batch_id)
        table = [
            [
                row.row_number,
                row.action,
                row.source_id,
                row.person_source_id,
                note["field"],
                note["message"],
            ]
            for row in batch.rows.exclude(errors=[]).order_by("row_number")
            for note in row.errors
        ]
        response = Response(
            {
                "columns": ["row", "result", "id", "person_id", "column", "message"],
                "rows": table,
            }
        )
        response["Content-Disposition"] = f'attachment; filename="import-{batch.kind}-errors.csv"'
        response["Cache-Control"] = "no-store"
        return response


class ImportTemplateView(ImportStaffMixin):
    """An empty file with the columns of a kind, for the person who fills it in."""

    renderer_classes = [ReportCsvRenderer]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="kind",
                type=str,
                enum=list(ImportKind.values),
                location=OpenApiParameter.PATH,
            )
        ],
        responses={(status.HTTP_200_OK, "text/csv"): OpenApiTypes.STR},
    )
    def get(self, request: Request, kind: str) -> Response:
        """Return the column names as CSV.

        Args:
            request: The incoming HTTP request.
            kind: What the rows describe.

        Returns:
            CSV with one line.

        Raises:
            NotFound: If there is no such kind of file.
        """
        if kind not in KINDS:
            raise NotFound("There is no such kind of file.")
        response = Response({"columns": list(import_fields(kind)), "rows": []})
        response["Content-Disposition"] = f'attachment; filename="{kind}.csv"'
        return response
