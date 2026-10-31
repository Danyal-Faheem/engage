"""URL routing for Engage REST API endpoints and OpenAPI documentation."""

from __future__ import annotations

from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework.routers import DefaultRouter

from .views import (
    AuthMeView,
    CalendarTokenView,
    EventViewSet,
    MembershipViewSet,
    MyInvolvementView,
    OrganizationViewSet,
    SchemaAccessPermission,
    UserCalendarFeedView,
)

router = DefaultRouter()
router.register(r"organizations", OrganizationViewSet, basename="organization")
router.register(r"memberships", MembershipViewSet, basename="membership")
router.register(r"events", EventViewSet, basename="event")

urlpatterns = [
    path("auth/me/", AuthMeView.as_view(), name="auth-me"),
    path("me/involvement/", MyInvolvementView.as_view(), name="my-involvement"),
    path("me/calendar-token/", CalendarTokenView.as_view(), name="calendar-token"),
    path("me/calendar.ics", UserCalendarFeedView.as_view(), name="user-calendar-feed"),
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
    path("", include(router.urls)),
]
