"""URL routing configuration for engage.fake_oauth provider endpoints."""

from __future__ import annotations

from django.urls import path

from .views import authorize_view, jwks_view, token_view, user_account_view, user_me_view

app_name = "fake_oauth"

urlpatterns = [
    path("oauth2/authorize", authorize_view, name="authorize"),
    path("oauth2/access_token", token_view, name="token"),
    path("auth/jwks.json", jwks_view, name="jwks"),
    path("api/user/v1/me", user_me_view, name="user_me"),
    path("api/user/v1/accounts/<str:username>", user_account_view, name="user_account"),
]
