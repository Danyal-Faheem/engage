"""URL routing configuration for the test-only Fake Canvas OAuth2 and REST v1 endpoints."""

from __future__ import annotations

from django.urls import path

from .views import (
    account_courses_view,
    course_detail_view,
    course_enrollments_view,
    course_sections_view,
    oauth_authorize_view,
    oauth_token_view,
    user_profile_view,
)

app_name = "fake_canvas"

urlpatterns = [
    path("login/oauth2/auth", oauth_authorize_view, name="oauth_authorize"),
    path("login/oauth2/token", oauth_token_view, name="oauth_token"),
    path("api/v1/users/self/profile", user_profile_view, name="user_profile"),
    path(
        "api/v1/accounts/<str:account_id>/courses",
        account_courses_view,
        name="account_courses",
    ),
    path("api/v1/courses/<str:course_id>", course_detail_view, name="course_detail"),
    path("api/v1/courses/<str:course_id>/sections", course_sections_view, name="course_sections"),
    path(
        "api/v1/courses/<str:course_id>/enrollments",
        course_enrollments_view,
        name="course_enrollments",
    ),
]
