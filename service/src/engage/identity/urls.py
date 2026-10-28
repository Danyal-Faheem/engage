"""URL routing configuration for engage.identity endpoints."""

from __future__ import annotations

from django.urls import path

from .views import callback_view, login_initiate_view, logout_view, providers_list_view

app_name = "identity"

urlpatterns = [
    path("providers/", providers_list_view, name="providers"),
    path("login/<uuid:provider_id>/", login_initiate_view, name="login"),
    path("callback/<uuid:provider_id>/", callback_view, name="callback"),
    path("logout/", logout_view, name="logout"),
]
