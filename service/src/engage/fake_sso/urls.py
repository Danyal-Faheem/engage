"""URL routing configuration for the test-only Fake SSO OIDC and SAML 2.0 endpoints."""

from __future__ import annotations

from django.urls import path

from .oidc_views import (
    oidc_authorize_view,
    oidc_discovery_view,
    oidc_jwks_view,
    oidc_token_view,
    oidc_userinfo_view,
)
from .saml_views import saml_sso_view

app_name = "fake_sso"

urlpatterns = [
    path(
        "oidc/.well-known/openid-configuration",
        oidc_discovery_view,
        name="oidc_discovery",
    ),
    path("oidc/jwks.json", oidc_jwks_view, name="oidc_jwks"),
    path("oidc/authorize", oidc_authorize_view, name="oidc_authorize"),
    path("oidc/token", oidc_token_view, name="oidc_token"),
    path("oidc/userinfo", oidc_userinfo_view, name="oidc_userinfo"),
    path("saml/sso", saml_sso_view, name="saml_sso"),
]
