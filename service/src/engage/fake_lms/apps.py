"""App configuration for engage.fake_lms."""

from __future__ import annotations

from django.apps import AppConfig


class FakeLMSConfig(AppConfig):
    """Django app configuration for the test-only LTI platform."""

    name = "engage.fake_lms"
    label = "fake_lms"
    verbose_name = "Fake LTI Platform"
