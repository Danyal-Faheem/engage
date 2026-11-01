"""App configuration for engage.fake_oauth."""

from __future__ import annotations

from django.apps import AppConfig


class FakeOAuthConfig(AppConfig):
    """Django app configuration for the Fake OAuth2 test provider."""

    name = "engage.fake_oauth"
    verbose_name = "Fake OAuth Provider"
