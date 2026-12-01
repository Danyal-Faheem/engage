"""Tests for demo mode: the one-click persona sign-in and the showcase seed."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.core.files.storage import default_storage
from django.core.management.base import CommandError
from django.middleware.csrf import get_token
from django.test import Client, RequestFactory
from django.urls import include, path
from django.utils import timezone

from engage.accounts.models import User
from engage.badges.services import active_awards_for
from engage.demo.management.commands.engage_seed_showcase import Command as ShowcaseSeed
from engage.demo.personas import OFFICER, STAFF, STUDENT
from engage.events.models import Attendance, Event, Registration
from engage.organizations.models import Announcement, Organization
from engage.reports.models import CampusDailyStats

# The demo routes on this module's own URLconf, as the fake-harness tests do, so these tests do
# not depend on ENGAGE_DEMO_MODE being set when pytest starts.
urlpatterns = [
    path("auth/demo/", include("engage.demo.urls", namespace="demo")),
]

_PROBE = """
import os
import django
os.environ["DJANGO_SETTINGS_MODULE"] = "engage.project.settings"
django.setup()
from django.urls import Resolver404, resolve
try:
    resolve("/auth/demo/personas/")
    print("routed")
except Resolver404:
    print("not routed")
"""


def _run_settings(code: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run Python code in a fresh interpreter that imports the Engage settings.

    Args:
        code: Source passed to ``python -c``.
        env: Environment overrides for the child process.

    Returns:
        The completed subprocess.
    """
    environment = os.environ.copy()
    for key in ("ENGAGE_DEMO_MODE", "ENGAGE_TEST_FAKE_OAUTH", "DATABASE_URL"):
        environment.pop(key, None)
    environment.update(
        {
            "DJANGO_SECRET_KEY": "demo-test-secret-key-0123456789abcdef",
            "DATABASE_URL": "postgresql://user:password@localhost/engage",
            "PYTHONPATH": str(Path(__file__).parents[1] / "src"),
        }
    )
    environment.update(env)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).parents[2],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def test_demo_mode_is_refused_without_debug() -> None:
    result = _run_settings(
        "import engage.project.settings",
        {"DJANGO_DEBUG": "0", "ENGAGE_DEMO_MODE": "1"},
    )

    assert result.returncode != 0
    assert "ENGAGE_DEMO_MODE requires DJANGO_DEBUG=1" in result.stderr


@pytest.mark.parametrize(
    ("demo", "routed"),
    [("0", False), ("1", True)],
)
def test_demo_routes_are_mounted_only_in_demo_mode(demo: str, routed: bool) -> None:
    result = _run_settings(_PROBE, {"DJANGO_DEBUG": "1", "ENGAGE_DEMO_MODE": demo})

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ("routed" if routed else "not routed")


def _seed(settings: Any, tmp_path: Path) -> None:
    """Run the showcase seed once, with its images written under the test's temporary folder.

    Args:
        settings: The pytest-django settings fixture.
        tmp_path: The test's temporary folder.
    """
    settings.DEBUG = True
    settings.ENGAGE_DEMO_MODE = True
    settings.MEDIA_ROOT = str(tmp_path / "media")
    ShowcaseSeed(stdout=io.StringIO()).handle()


def _csrf_client(host: str = "localhost") -> tuple[Client, str]:
    """Return a client that enforces CSRF, and the token a page would send with a POST.

    Args:
        host: The Host header the client sends.

    Returns:
        The client and the CSRF token for its requests.
    """
    client = Client(enforce_csrf_checks=True, HTTP_HOST=host)
    request = RequestFactory().get("/")
    token = get_token(request)
    client.cookies["engage_csrftoken"] = request.META["CSRF_COOKIE"]
    return client, token


def _sign_in(client: Client, token: str | None, body: Any) -> Any:
    """POST a sign-in request, sending the CSRF token when one is given.

    Args:
        client: The client to use.
        token: CSRF token for the request header, or None to send none.
        body: The JSON body, or raw text when it is a string.

    Returns:
        The response.
    """
    headers = {"HTTP_X_CSRFTOKEN": token} if token else {}
    payload = body if isinstance(body, str) else json.dumps(body)
    return client.post(
        "/auth/demo/sign-in/", data=payload, content_type="application/json", **headers
    )


@pytest.mark.django_db
def test_personas_lists_only_the_seeded_people(settings: Any, tmp_path: Path) -> None:
    settings.ROOT_URLCONF = __name__
    settings.ENGAGE_DEMO_MODE = True
    settings.DEBUG = True
    client = Client(HTTP_HOST="localhost")

    assert client.get("/auth/demo/personas/").json() == {"personas": []}

    _seed(settings, tmp_path)
    personas = client.get("/auth/demo/personas/").json()["personas"]

    assert [persona["key"] for persona in personas] == ["student", "officer", "staff"]
    assert personas[0]["name"] == STUDENT.name


@pytest.mark.django_db
def test_sign_in_starts_a_session_as_the_chosen_persona(settings: Any, tmp_path: Path) -> None:
    settings.ROOT_URLCONF = __name__
    _seed(settings, tmp_path)
    client, token = _csrf_client()

    response = _sign_in(client, token, {"persona": "officer"})

    assert response.status_code == 200
    assert response.json() == {"name": OFFICER.name}
    officer = User.objects.get(email=OFFICER.email)
    assert client.session["_auth_user_id"] == str(officer.pk)
    assert "no-store" in response["Cache-Control"]


@pytest.mark.django_db
def test_sign_in_needs_a_csrf_token_and_a_known_persona(settings: Any, tmp_path: Path) -> None:
    settings.ROOT_URLCONF = __name__
    _seed(settings, tmp_path)
    client, token = _csrf_client()

    assert _sign_in(client, None, {"persona": "student"}).status_code == 403
    assert _sign_in(client, token, {"persona": "admin"}).status_code == 400
    assert _sign_in(client, token, "not json").status_code == 400
    assert _sign_in(client, token, {"persona": ["student"]}).status_code == 400
    assert client.get("/auth/demo/sign-in/").status_code == 405
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_sign_in_refuses_any_host_but_loopback(settings: Any, tmp_path: Path) -> None:
    settings.ROOT_URLCONF = __name__
    _seed(settings, tmp_path)
    client, token = _csrf_client(host="testserver")

    response = _sign_in(client, token, {"persona": "student"})

    assert response.status_code == 403
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_demo_endpoints_are_404_when_demo_mode_is_off(settings: Any, tmp_path: Path) -> None:
    settings.ROOT_URLCONF = __name__
    _seed(settings, tmp_path)
    settings.ENGAGE_DEMO_MODE = False
    client, token = _csrf_client()

    assert client.get("/auth/demo/personas/", HTTP_HOST="localhost").status_code == 404
    assert _sign_in(client, token, {"persona": "student"}).status_code == 404


@pytest.mark.django_db
def test_seed_builds_the_showcase_and_runs_once(settings: Any, tmp_path: Path) -> None:
    _seed(settings, tmp_path)

    robotics = Organization.objects.get(slug="robotics-society")
    culinary = Organization.objects.get(slug="culinary-guild")
    for club in (robotics, culinary):
        assert club.logo is not None and club.cover is not None
        assert club.logo_url == "" and club.cover_image_url == ""
        assert default_storage.exists(club.logo.file.name)
        assert default_storage.exists(club.cover.file.name)

    student = User.objects.get(email=STUDENT.email)
    staff = User.objects.get(email=STAFF.email)
    assert staff.is_staff and not student.is_staff

    build_night = Event.objects.get(title="Intro to ROS 2 Build Night")
    assert build_night.capacity == 12 and build_night.waitlist_enabled
    assert build_night.registrations.filter(status=Registration.Status.REGISTERED).count() == 12
    assert (
        build_night.registrations.get(user=student).status == Registration.Status.WAITLISTED
    )
    assert Event.objects.filter(title="Friday Rover Lab", series__isnull=False).count() >= 2
    assert Announcement.objects.count() == 4
    assert Attendance.objects.filter(registration__user=student).exists()
    assert active_awards_for(student).exists()

    yesterday = timezone.localdate() - timedelta(days=1)
    assert CampusDailyStats.objects.filter(date=yesterday).exists()
    assert CampusDailyStats.objects.filter(date__lt=timezone.localdate()).count() >= 35

    # A second run finds the staff account and changes nothing.
    before = Announcement.objects.count()
    output = io.StringIO()
    ShowcaseSeed(stdout=output).handle()
    assert "already seeded" in output.getvalue()
    assert Announcement.objects.count() == before


@pytest.mark.django_db
def test_seed_is_refused_without_demo_mode(settings: Any, tmp_path: Path) -> None:
    settings.DEBUG = True
    settings.ENGAGE_DEMO_MODE = False
    settings.MEDIA_ROOT = str(tmp_path / "media")

    with pytest.raises(CommandError, match="ENGAGE_DEMO_MODE=1"):
        ShowcaseSeed(stdout=io.StringIO()).handle()
    assert not User.objects.filter(email=STAFF.email).exists()
