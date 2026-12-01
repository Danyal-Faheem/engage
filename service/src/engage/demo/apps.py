"""App configuration for engage.demo."""

from __future__ import annotations

from django.apps import AppConfig


class DemoConfig(AppConfig):
    """Django app configuration for demo mode."""

    name = "engage.demo"
    verbose_name = "Demo mode"
