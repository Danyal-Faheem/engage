"""URL routing for the test-only LTI platform and the fake Open edX REST surface."""

from __future__ import annotations

from django.urls import include, path

from .openedx import urlpatterns as openedx_urlpatterns
from .views import authorize_view, deep_link_return_view, index_view, jwks_view, launch_view

app_name = "fake_lms"

urlpatterns = [
    path("", index_view, name="index"),
    path("launch/", launch_view, name="launch"),
    path("auth/login/", authorize_view, name="authorize"),
    path("jwks/", jwks_view, name="jwks"),
    path("deep-link/return/", deep_link_return_view, name="deep_link_return"),
    path("openedx/", include(openedx_urlpatterns)),
]
