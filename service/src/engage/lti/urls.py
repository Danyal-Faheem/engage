"""URL routing for LTI 1.3 endpoints."""

from django.urls import path

from .views import launch_view, login_view

app_name = "lti"

urlpatterns = [
    path("login/", login_view, name="login"),
    path("launch/", launch_view, name="launch"),
]
