"""App configuration for engage.fake_sso."""

from __future__ import annotations

from django.apps import AppConfig


class FakeSsoConfig(AppConfig):
    """Django app configuration for the test-only Fake SSO harness."""

    name = "engage.fake_sso"
    verbose_name = "Fake SSO Harness"
