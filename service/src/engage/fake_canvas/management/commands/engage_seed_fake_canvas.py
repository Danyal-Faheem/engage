"""Management command to configure a Canvas connector and LoginProvider against fake_canvas."""

from __future__ import annotations

import os
import urllib.error
import urllib.request
from argparse import ArgumentParser
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from engage.accounts.models import User
from engage.connectors.models import Connector
from engage.connectors.services import discover_courses, track_course
from engage.fake_canvas.views import API_TOKEN, OAUTH_CLIENT_ID, OAUTH_CLIENT_SECRET, USER_PROFILES
from engage.identity.models import LoginProvider, ProviderAccount

# Served only when the backend runs with ENGAGE_TEST_FAKE_CANVAS=1. A token-less request gets 401.
FAKE_CANVAS_PROBE_PATH = "/fake_canvas/api/v1/users/self/profile"
DEV_SERVER_HINT = (
    "DJANGO_DEBUG=1 ENGAGE_TEST_FAKE_CANVAS=1 "
    "uv run --package engage-service python service/manage.py runserver 127.0.0.1:8002"
)


def _require_backend(backend_url: str) -> None:
    """Fail before any write unless the backend answers and mounts fake Canvas.

    Any HTTP status except 404 counts as mounted. The profile endpoint answers 401 without a
    token, so only a missing route means the server runs without ENGAGE_TEST_FAKE_CANVAS=1.

    Args:
        backend_url: Backend base URL for server-to-server calls.

    Raises:
        CommandError: If the backend does not answer, or does not serve fake Canvas.
    """
    try:
        with urllib.request.urlopen(f"{backend_url}{FAKE_CANVAS_PROBE_PATH}", timeout=5):
            pass
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise CommandError(
                f"The backend at {backend_url} has no fake Canvas; "
                f"start the dev server first: {DEV_SERVER_HINT}"
            ) from exc
    except OSError as exc:
        raise CommandError(
            f"Cannot reach the backend at {backend_url}; "
            f"start the dev server first: {DEV_SERVER_HINT}"
        ) from exc


class Command(BaseCommand):
    """Configure a Canvas LoginProvider and Connector pointing at ``engage.fake_canvas``.

    Test only. Available only when ``ENGAGE_TEST_FAKE_CANVAS=1`` and ``DJANGO_DEBUG=1``.
    Disables non-Canvas connectors so ``resolve_theme()`` resolves the ``"canvas"`` preset,
    discovers courses from ``fake_canvas``, and tracks course ``"101"`` for sync.
    """

    help = "Seed Canvas LoginProvider and Connector pointing at fake_canvas (test only)."

    def add_arguments(self, parser: ArgumentParser) -> None:
        """Define command arguments.

        Args:
            parser: Argument parser for this command.
        """
        parser.add_argument(
            "--base-url",
            type=str,
            default="http://localhost:5173",
            help="Browser-facing base URL (default: http://localhost:5173).",
        )
        parser.add_argument(
            "--backend-url",
            type=str,
            default="http://127.0.0.1:8002",
            help="Backend base URL for server-to-server calls (default: http://127.0.0.1:8002).",
        )
        parser.add_argument(
            "--course-id",
            type=str,
            default="101",
            help="Fake Canvas course ID to track for sync (default: 101).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Create Canvas LoginProvider, Connector, observer account, and tracked course.

        Args:
            *args: Unused positional arguments.
            **options: Parsed CLI options.

        Raises:
            CommandError: If DEBUG or ENABLE_FAKE_CANVAS is disabled, or the backend is not running
                with fake Canvas. Both are checked before anything is written.
        """
        if not settings.DEBUG or not getattr(settings, "ENABLE_FAKE_CANVAS", False):
            raise CommandError(
                "engage_seed_fake_canvas requires DJANGO_DEBUG=1 and ENGAGE_TEST_FAKE_CANVAS=1"
            )

        os.environ.setdefault("FAKE_CANVAS_OAUTH_SECRET", OAUTH_CLIENT_SECRET)
        os.environ.setdefault("FAKE_CANVAS_API_TOKEN", API_TOKEN)

        base_url: str = options["base_url"].rstrip("/")
        backend_url: str = options["backend_url"].rstrip("/")
        course_id: str = options["course_id"].strip()

        _require_backend(backend_url)
        with transaction.atomic():
            Connector.objects.exclude(kind=Connector.Kind.CANVAS).filter(enabled=True).update(
                enabled=False, disabled_by_platform_at=None
            )
            provider, _ = LoginProvider.objects.update_or_create(
                kind="canvas",
                name="Campus Canvas",
                defaults={
                    "client_id": OAUTH_CLIENT_ID,
                    "client_secret_env": "FAKE_CANVAS_OAUTH_SECRET",
                    "base_url": f"{base_url}/fake_canvas",
                    "internal_base_url": f"{backend_url}/fake_canvas",
                    "enabled": True,
                    "disabled_by_platform_at": None,
                },
            )
            connector, _ = Connector.objects.update_or_create(
                kind=Connector.Kind.CANVAS,
                base_url=f"{base_url}/fake_canvas",
                defaults={
                    "name": "Fake Canvas",
                    "login_provider": provider,
                    "internal_base_url": f"{backend_url}/fake_canvas",
                    "client_secret_env": "FAKE_CANVAS_API_TOKEN",
                    "external_account_id": "self",
                    "create_course_spaces": True,
                    "create_group_spaces": True,
                    "course_staff_manage_spaces": True,
                    "enabled": True,
                    "disabled_by_platform_at": None,
                },
            )
            observer_profile = USER_PROFILES["observer"]
            observer_user, _ = User.objects.update_or_create(
                email=observer_profile["primary_email"],
                defaults={
                    "display_name": observer_profile["name"],
                    "is_staff": False,
                    "is_active": True,
                },
            )
            ProviderAccount.objects.update_or_create(
                provider=provider,
                user=observer_user,
                defaults={
                    "external_user_id": str(observer_profile["id"]),
                    "username": observer_profile["login_id"],
                },
            )

        discovered = discover_courses(connector)
        track_course(connector, course_id)
        self.stdout.write(
            self.style.SUCCESS(
                f"Configured Fake Canvas ({len(discovered)} courses, tracked {course_id})."
            )
        )
