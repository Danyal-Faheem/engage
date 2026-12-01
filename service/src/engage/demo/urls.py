"""URL routes for demo mode. They are mounted under /auth/demo/ only when ENGAGE_DEMO_MODE is on."""

from __future__ import annotations

from django.urls import path

from .views import DemoPersonasView, DemoSignInView

app_name = "demo"

urlpatterns = [
    path("personas/", DemoPersonasView.as_view(), name="personas"),
    path("sign-in/", DemoSignInView.as_view(), name="sign_in"),
]
