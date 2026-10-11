"""URL routing for Engage REST API endpoints and OpenAPI documentation."""

from __future__ import annotations

from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework.routers import DefaultRouter

from .views import (
    AuthMeView,
    EventViewSet,
    MembershipViewSet,
    MyInvolvementView,
    OrganizationViewSet,
)

router = DefaultRouter()
router.register(r"organizations", OrganizationViewSet, basename="organization")
router.register(r"memberships", MembershipViewSet, basename="membership")
router.register(r"events", EventViewSet, basename="event")

urlpatterns = [
    path("auth/me/", AuthMeView.as_view(), name="auth-me"),
    path("me/involvement/", MyInvolvementView.as_view(), name="my-involvement"),
    path("schema/", SpectacularAPIView.as_view(), name="api-schema"),
    path("docs/", SpectacularSwaggerView.as_view(url_name="api-schema"), name="api-docs"),
    path("swagger-ui/", SpectacularSwaggerView.as_view(url_name="api-schema"), name="swagger-ui"),
    path("", include(router.urls)),
]
