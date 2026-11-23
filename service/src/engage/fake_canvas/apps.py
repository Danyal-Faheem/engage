"""App configuration for engage.fake_canvas."""

from __future__ import annotations

from django.apps import AppConfig


class FakeCanvasConfig(AppConfig):
    """Django app configuration for the test-only Fake Canvas harness."""

    name = "engage.fake_canvas"
    verbose_name = "Fake Canvas Harness"
