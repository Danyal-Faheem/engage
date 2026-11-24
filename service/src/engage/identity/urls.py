"""URL routing configuration for engage.identity endpoints."""

from __future__ import annotations

from django.urls import path

from .views import (
    callback_view,
    confirm_lti_link_view,
    login_initiate_view,
    logout_view,
    providers_list_view,
    saml_acs_view,
    saml_complete_view,
    saml_metadata_view,
)

app_name = "identity"

urlpatterns = [
    path("providers/", providers_list_view, name="providers"),
    path("login/<uuid:provider_id>/", login_initiate_view, name="login"),
    path("callback/<uuid:provider_id>/", callback_view, name="callback"),
    path("confirm-link/", confirm_lti_link_view, name="confirm_link"),
    path("saml/metadata/<uuid:provider_id>/", saml_metadata_view, name="saml_metadata"),
    path("saml/acs/<uuid:provider_id>/", saml_acs_view, name="saml_acs"),
    path("saml/complete/<str:token>/", saml_complete_view, name="saml_complete"),
    path("logout/", logout_view, name="logout"),
]
