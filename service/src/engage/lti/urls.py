"""URL routing for LTI 1.3 endpoints."""

from django.urls import path

from .views import (
    continue_view,
    deep_link_picker_view,
    deep_link_return_view,
    jwks_view,
    launch_view,
    login_view,
    platform_connect_view,
    platform_disconnect_view,
    platform_nudge_view,
    register_view,
)

app_name = "lti"

urlpatterns = [
    path("jwks/", jwks_view, name="jwks"),
    path("login/", login_view, name="login"),
    path("launch/", launch_view, name="launch"),
    path("continue/<str:token>/", continue_view, name="continue"),
    path("platform/connect/", platform_connect_view, name="platform_connect"),
    path("platform/disconnect/", platform_disconnect_view, name="platform_disconnect"),
    path("platform/nudge/", platform_nudge_view, name="platform_nudge"),
    path("register/<str:invite_token>/", register_view, name="register"),
    path("deep-link/<str:token>/picker", deep_link_picker_view, name="deep_link_picker"),
    path("deep-link/<uuid:session_id>/return/", deep_link_return_view, name="deep_link_return"),
]
