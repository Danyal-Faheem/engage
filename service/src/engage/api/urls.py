"""URL routing for Engage REST API endpoints and OpenAPI documentation."""

from __future__ import annotations

from django.urls import include, path, re_path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework.routers import DefaultRouter

from .views import (
    AuthMeView,
    CalendarTokenRevokeView,
    CalendarTokenView,
    CampusCalendarFeedView,
    CampusReportView,
    ClubApplicationViewSet,
    ClubCalendarFeedView,
    ClubRenewalViewSet,
    ContentReportViewSet,
    CourseAttendanceSummaryView,
    DeepLinkViewSet,
    EventAttendanceCsvView,
    EventSeriesViewSet,
    EventViewSet,
    ImportBatchViewSet,
    ImportedSeatViewSet,
    ImportErrorsView,
    ImportTemplateView,
    MediaUploadView,
    MembershipViewSet,
    MyBadgesView,
    MyCourseDataView,
    MyInvolvementView,
    MyNotificationPreferencesView,
    MyNotificationsReadView,
    MyNotificationsView,
    MyPushSubscriptionCheckView,
    MyPushSubscriptionsView,
    MyRecordShareRevokeView,
    MyRecordSharesView,
    MyRecordView,
    OrganizationReportView,
    OrganizationViewSet,
    PublicRecordView,
    SchemaAccessPermission,
    SetupAcknowledgeView,
    SetupHealthView,
    SetupNetworkChecksView,
    SetupTestEmailView,
    SetupUnacknowledgeView,
    TermViewSet,
    ThemeView,
    UserAccountDeleteView,
    UserCalendarFeedView,
    UserDataExportView,
    UserPreferencesView,
    UserRecommendationsView,
)

router = DefaultRouter()
router.register(r"organizations", OrganizationViewSet, basename="organization")
router.register(r"memberships", MembershipViewSet, basename="membership")
router.register(r"events", EventViewSet, basename="event")
router.register(r"event-series", EventSeriesViewSet, basename="event-series")
router.register(r"deep-links", DeepLinkViewSet, basename="deep-link")
router.register(r"terms", TermViewSet, basename="term")
router.register(r"applications", ClubApplicationViewSet, basename="club-application")
router.register(r"renewals", ClubRenewalViewSet, basename="club-renewal")
router.register(r"content-reports", ContentReportViewSet, basename="content-report")
router.register(r"imports/seats", ImportedSeatViewSet, basename="imported-seat")
router.register(r"imports", ImportBatchViewSet, basename="import")

urlpatterns = [
    path("theme/", ThemeView.as_view(), name="theme"),
    path("media/", MediaUploadView.as_view(), name="media-upload"),
    path("auth/me/", AuthMeView.as_view(), name="auth-me"),
    path("me/involvement/", MyInvolvementView.as_view(), name="my-involvement"),
    path("me/calendar-token/", CalendarTokenView.as_view(), name="calendar-token"),
    path(
        "me/calendar-token/revoke/",
        CalendarTokenRevokeView.as_view(),
        name="calendar-token-revoke",
    ),
    path("me/badges/", MyBadgesView.as_view(), name="my-badges"),
    path("me/record/", MyRecordView.as_view(), name="my-record"),
    path("me/record/shares/", MyRecordSharesView.as_view(), name="my-record-shares"),
    path(
        "me/record/shares/<uuid:pk>/revoke/",
        MyRecordShareRevokeView.as_view(),
        name="my-record-share-revoke",
    ),
    path("record/<str:token>/", PublicRecordView.as_view(), name="public-record"),
    path("calendar/campus.ics", CampusCalendarFeedView.as_view(), name="campus-calendar-feed"),
    path(
        "calendar/clubs/<str:ref>.ics",
        ClubCalendarFeedView.as_view(),
        name="club-calendar-feed",
    ),
    path("me/calendar.ics", UserCalendarFeedView.as_view(), name="user-calendar-feed"),
    path("me/recommendations/", UserRecommendationsView.as_view(), name="user-recommendations"),
    path("me/preferences/", UserPreferencesView.as_view(), name="user-preferences"),
    path("me/notifications/", MyNotificationsView.as_view(), name="my-notifications"),
    path(
        "me/notifications/read/",
        MyNotificationsReadView.as_view(),
        name="my-notifications-read",
    ),
    path(
        "me/notification-preferences/",
        MyNotificationPreferencesView.as_view(),
        name="my-notification-preferences",
    ),
    path(
        "me/push-subscriptions/",
        MyPushSubscriptionsView.as_view(),
        name="my-push-subscriptions",
    ),
    path(
        "me/push-subscriptions/check/",
        MyPushSubscriptionCheckView.as_view(),
        name="my-push-subscription-check",
    ),
    path("me/course-data/", MyCourseDataView.as_view(), name="my-course-data"),
    path("me/export/", UserDataExportView.as_view(), name="user-data-export"),
    path("me/delete/", UserAccountDeleteView.as_view(), name="user-account-delete"),
    re_path(
        r"^events/(?P<pk>[0-9a-fA-F-]+)/attendance\.csv/?$",
        EventAttendanceCsvView.as_view(),
        name="event-attendance-csv",
    ),
    re_path(
        r"^events/(?P<pk>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/calendar\.ics/?$",
        EventViewSet.as_view({"get": "calendar_ics"}),
        name="event-calendar-ics",
    ),
    re_path(
        r"^courses/(?P<id>[0-9a-fA-F-]+)/attendance-summary/?$",
        CourseAttendanceSummaryView.as_view(),
        name="course-attendance-summary",
    ),
    path("reports/campus/", CampusReportView.as_view(), name="reports-campus"),
    path(
        "reports/organizations/<uuid:pk>/",
        OrganizationReportView.as_view(),
        name="reports-organization",
    ),
    path("imports/<uuid:batch_id>/errors.csv", ImportErrorsView.as_view(), name="import-errors"),
    path("imports/templates/<str:kind>.csv", ImportTemplateView.as_view(), name="import-template"),
    path("staff/setup/", SetupHealthView.as_view(), name="setup-health"),
    path(
        "staff/setup/network-checks/",
        SetupNetworkChecksView.as_view(),
        name="setup-network-checks",
    ),
    path("staff/setup/acknowledge/", SetupAcknowledgeView.as_view(), name="setup-acknowledge"),
    path(
        "staff/setup/acknowledge/<str:key>/",
        SetupUnacknowledgeView.as_view(),
        name="setup-unacknowledge",
    ),
    path("staff/setup/test-email/", SetupTestEmailView.as_view(), name="setup-test-email"),
    path(
        "schema/",
        SpectacularAPIView.as_view(permission_classes=[SchemaAccessPermission]),
        name="api-schema",
    ),
    path(
        "docs/",
        SpectacularSwaggerView.as_view(
            url_name="api-schema", permission_classes=[SchemaAccessPermission]
        ),
        name="api-docs",
    ),
    path(
        "swagger-ui/",
        SpectacularSwaggerView.as_view(
            url_name="api-schema", permission_classes=[SchemaAccessPermission]
        ),
        name="swagger-ui",
    ),
    path(
        "",
        include(
            [
                p
                for p in router.urls
                if not (getattr(p, "name", None) or "").startswith("event-calendar-ics")
            ]
        ),
    ),
]
