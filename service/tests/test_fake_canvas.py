"""Integration tests for engage.fake_canvas OAuth2 and REST v1 harness."""

from __future__ import annotations

import importlib
import importlib.util
import io
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client
from django.urls import include, path
from django.utils import timezone
from requests.adapters import BaseAdapter
from requests.structures import CaseInsensitiveDict

from engage.accounts.models import User
from engage.branding import resolve_theme
from engage.connectors.adapters.canvas import CANVAS_ALLOWLIST, CanvasConnectorAdapter
from engage.connectors.http import ConnectorHttpClient
from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
    SyncJob,
)
from engage.connectors.services import discover_courses, sync_course, track_course
from engage.fake_canvas.management.commands.engage_fake_canvas_enrol import (
    Command as EnrolFakeCanvasCommand,
)
from engage.fake_canvas.management.commands.engage_seed_fake_canvas import (
    Command as SeedFakeCanvasCommand,
)
from engage.fake_canvas.views import (
    API_TOKEN,
    OAUTH_CLIENT_ID,
    OAUTH_CLIENT_SECRET,
    USER_PROFILES,
)
from engage.identity.adapters.canvas import CanvasOAuthAdapter
from engage.identity.models import LoginProvider, ProviderAccount
from engage.organizations.models import Membership, Organization

urlpatterns = [
    path("fake_canvas/", include("engage.fake_canvas.urls", namespace="fake_canvas")),
    path("auth/", include("engage.identity.urls")),
]

SETTINGS_PATH = Path(importlib.import_module("engage.project.settings").__file__ or "")
STRONG_SECRET = "fake-canvas-gating-test-secret-0123456789abcdef"
BASE = "http://testserver/fake_canvas"


class _DjangoClientAdapter(BaseAdapter):
    """Transport forwarding ``requests.Session`` traffic to Django's test client in-process."""

    def __init__(self, client: Client) -> None:
        super().__init__()
        self._client = client

    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: Any = None,
        verify: Any = True,
        cert: Any = None,
        proxies: Any = None,
    ) -> requests.Response:
        parts = urlsplit(request.url or "")
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        extra: dict[str, str] = {}
        if "Authorization" in request.headers:
            extra["HTTP_AUTHORIZATION"] = request.headers["Authorization"]
        body = request.body or b""
        if isinstance(body, str):
            body = body.encode()
        response = self._client.generic(
            request.method or "GET",
            target,
            data=body,
            content_type=request.headers.get("Content-Type", "application/octet-stream"),
            **extra,
        )
        content = response.content
        out = requests.Response()
        out.status_code = response.status_code
        out.headers = CaseInsensitiveDict(response.items())
        out._content = content
        out.raw = io.BytesIO(content)
        out.encoding = "utf-8"
        out.reason = response.reason_phrase
        out.url = request.url or ""
        out.request = request
        return out

    def close(self) -> None:
        """Release nothing because no socket is held."""


def _bridge_session(client: Client) -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    session.mount("http://testserver/", _DjangoClientAdapter(client))
    return session


def _load_settings(monkeypatch: pytest.MonkeyPatch, *, debug: str, flag: str | None) -> Any:
    monkeypatch.setenv("DJANGO_DEBUG", debug)
    monkeypatch.setenv("DJANGO_SECRET_KEY", STRONG_SECRET)
    monkeypatch.setenv("DATABASE_URL", "postgresql://engage:engage@localhost:5432/engage")
    if flag is None:
        monkeypatch.delenv("ENGAGE_TEST_FAKE_CANVAS", raising=False)
    else:
        monkeypatch.setenv("ENGAGE_TEST_FAKE_CANVAS", flag)
    spec = importlib.util.spec_from_file_location("engage_canvas_settings_probe", SETTINGS_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fake_canvas_settings_gating(monkeypatch: pytest.MonkeyPatch) -> None:
    """ENGAGE_TEST_FAKE_CANVAS is refused without DEBUG and opt-in under DEBUG."""
    with pytest.raises(
        ImproperlyConfigured, match="ENGAGE_TEST_FAKE_CANVAS requires DJANGO_DEBUG=1"
    ):
        _load_settings(monkeypatch, debug="0", flag="1")

    enabled = _load_settings(monkeypatch, debug="1", flag="1")
    assert enabled.ENABLE_FAKE_CANVAS is True
    assert "engage.fake_canvas" in enabled.INSTALLED_APPS

    disabled = _load_settings(monkeypatch, debug="1", flag=None)
    assert disabled.ENABLE_FAKE_CANVAS is False
    assert "engage.fake_canvas" not in disabled.INSTALLED_APPS


@pytest.mark.urls(__name__)
def test_fake_canvas_oauth_endpoints(client: Client) -> None:
    """OAuth authorize, token, and profile views match CanvasOAuthAdapter expectations."""
    missing_redirect = client.get("/fake_canvas/login/oauth2/auth")
    assert missing_redirect.status_code == 400

    for bad_redirect in ("javascript:alert(1)", "//evil.example/cb"):
        invalid_redirect = client.get(
            "/fake_canvas/login/oauth2/auth",
            {"client_id": OAUTH_CLIENT_ID, "redirect_uri": bad_redirect, "state": "st-bad"},
        )
        assert invalid_redirect.status_code == 400

    picker = client.get(
        "/fake_canvas/login/oauth2/auth",
        {"client_id": OAUTH_CLIENT_ID, "redirect_uri": "http://testserver/cb", "state": "st-1"},
    )
    assert picker.status_code == 200
    assert b"Sign In with Campus Canvas" in picker.content
    assert b"Sign In as Canvas Learner" in picker.content

    auto = client.get(
        "/fake_canvas/login/oauth2/auth",
        {
            "client_id": OAUTH_CLIENT_ID,
            "redirect_uri": "http://testserver/cb",
            "state": "st-2",
            "auto_approve": "1",
        },
    )
    assert auto.status_code == 302
    assert parse_qs(urlsplit(auto["Location"]).query) == {"code": ["learner"], "state": ["st-2"]}

    denied = client.post(
        "/fake_canvas/login/oauth2/auth",
        {"redirect_uri": "http://testserver/cb", "state": "st-3", "error": "access_denied"},
    )
    assert denied.status_code == 302
    assert parse_qs(urlsplit(denied["Location"]).query) == {
        "error": ["access_denied"],
        "state": ["st-3"],
    }

    bad_client = client.post(
        "/fake_canvas/login/oauth2/token",
        {
            "grant_type": "authorization_code",
            "code": "learner",
            "client_id": "wrong-client",
            "client_secret": OAUTH_CLIENT_SECRET,
        },
    )
    assert bad_client.status_code == 401

    bad_secret = client.post(
        "/fake_canvas/login/oauth2/token",
        {
            "grant_type": "authorization_code",
            "code": "learner",
            "client_id": OAUTH_CLIENT_ID,
            "client_secret": "wrong",
        },
    )
    assert bad_secret.status_code == 401

    token_res = client.post(
        "/fake_canvas/login/oauth2/token",
        {
            "grant_type": "authorization_code",
            "code": "learner",
            "client_id": OAUTH_CLIENT_ID,
            "client_secret": OAUTH_CLIENT_SECRET,
        },
    )
    assert token_res.status_code == 200
    token_data = token_res.json()
    assert token_data["user"] == {
        "id": USER_PROFILES["learner"]["id"],
        "name": USER_PROFILES["learner"]["name"],
        "global_id": USER_PROFILES["learner"]["global_id"],
    }
    access_token = token_data["access_token"]

    assert client.get("/fake_canvas/api/v1/users/self/profile").status_code == 401
    profile_res = client.get(
        "/fake_canvas/api/v1/users/self/profile",
        HTTP_AUTHORIZATION=f"Bearer {access_token}",
    )
    assert profile_res.status_code == 200
    assert profile_res.json() == {
        "id": USER_PROFILES["learner"]["id"],
        "name": USER_PROFILES["learner"]["name"],
        "primary_email": USER_PROFILES["learner"]["primary_email"],
        "login_id": USER_PROFILES["learner"]["login_id"],
    }


@pytest.mark.urls(__name__)
def test_fake_canvas_rest_endpoints_auth_filters_and_pagination(client: Client) -> None:
    """REST v1 endpoints enforce Bearer auth, Link pagination, includes, and filters."""
    assert client.get("/fake_canvas/api/v1/accounts/self/courses").status_code == 401
    assert (
        client.get(
            "/fake_canvas/api/v1/accounts/self/courses",
            HTTP_AUTHORIZATION="Bearer wrong-token",
        ).status_code
        == 401
    )

    auth = {"HTTP_AUTHORIZATION": f"Bearer {API_TOKEN}"}
    page1 = client.get(
        "/fake_canvas/api/v1/accounts/self/courses",
        [("per_page", "1"), ("include[]", "term"), ("include[]", "total_students")],
        **auth,
    )
    assert page1.status_code == 200
    rows1 = page1.json()
    assert len(rows1) == 1
    assert rows1[0]["id"] == 101
    assert rows1[0]["term"]["name"] == "Fall 2026"
    assert rows1[0]["total_students"] == 2
    assert 'rel="next"' in page1["Link"]

    next_url = page1["Link"].split(">")[0].lstrip("<")
    parsed_next = urlsplit(next_url)
    page2 = client.get(f"{parsed_next.path}?{parsed_next.query}", **auth)
    assert page2.status_code == 200
    assert page2.json()[0]["id"] == 102

    filtered = client.get(
        "/fake_canvas/api/v1/accounts/self/courses",
        [("enrollment_type[]", "observer")],
        **auth,
    )
    assert filtered.status_code == 200
    assert [row["id"] for row in filtered.json()] == [101]

    enroll_p1 = client.get("/fake_canvas/api/v1/courses/101/enrollments", {"per_page": "3"}, **auth)
    assert enroll_p1.status_code == 200
    assert len(enroll_p1.json()) == 3
    assert 'rel="next"' in enroll_p1["Link"]
    next_enroll = urlsplit(enroll_p1["Link"].split(">")[0].lstrip("<"))
    enroll_p2 = client.get(f"{next_enroll.path}?{next_enroll.query}", **auth)
    all_enrollments = enroll_p1.json() + enroll_p2.json()
    assert {row["type"] for row in all_enrollments} == {
        "TeacherEnrollment",
        "TaEnrollment",
        "DesignerEnrollment",
        "StudentEnrollment",
        "ObserverEnrollment",
    }

    sections = client.get("/fake_canvas/api/v1/courses/101/sections", **auth)
    assert sections.status_code == 200
    assert [row["name"] for row in sections.json()] == ["Section A", "Section B"]


@pytest.mark.django_db
@pytest.mark.urls(__name__)
def test_canvas_connector_adapter_syncs_and_filters_observers_via_fake_canvas(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CanvasConnectorAdapter paginates Link headers, syncs spaces, and excludes observers."""
    monkeypatch.setenv("FAKE_CANVAS_OAUTH_SECRET", OAUTH_CLIENT_SECRET)
    monkeypatch.setenv("FAKE_CANVAS_API_TOKEN", API_TOKEN)

    provider = LoginProvider.objects.create(
        kind="canvas",
        name="Campus Canvas",
        base_url=BASE,
        internal_base_url=BASE,
        client_id=OAUTH_CLIENT_ID,
        client_secret_env="FAKE_CANVAS_OAUTH_SECRET",
    )
    connector = Connector.objects.create(
        kind=Connector.Kind.CANVAS,
        name="Fake Canvas",
        login_provider=provider,
        base_url=BASE,
        internal_base_url=BASE,
        client_secret_env="FAKE_CANVAS_API_TOKEN",
        create_course_spaces=True,
        create_group_spaces=True,
        course_staff_manage_spaces=True,
    )
    assert resolve_theme()["preset"] == "canvas"

    learner = User.objects.create_user(
        email=USER_PROFILES["learner"]["primary_email"], display_name="Clara Canvas"
    )
    observer = User.objects.create_user(
        email=USER_PROFILES["observer"]["primary_email"], display_name="Owen Observer"
    )
    instructor = User.objects.create_user(
        email=USER_PROFILES["instructor"]["primary_email"], display_name="Ian Instructor"
    )
    ProviderAccount.objects.create(
        provider=provider,
        user=learner,
        external_user_id=str(USER_PROFILES["learner"]["id"]),
        username=USER_PROFILES["learner"]["login_id"],
    )
    ProviderAccount.objects.create(
        provider=provider,
        user=observer,
        external_user_id=str(USER_PROFILES["observer"]["id"]),
        username=USER_PROFILES["observer"]["login_id"],
    )
    ProviderAccount.objects.create(
        provider=provider,
        user=instructor,
        external_user_id=str(USER_PROFILES["instructor"]["id"]),
        username=USER_PROFILES["instructor"]["login_id"],
    )

    bridge = _bridge_session(client)
    seen_urls: list[str] = []
    orig_send = bridge.send

    def tracking_send(request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        seen_urls.append(request.url or "")
        return orig_send(request, **kwargs)

    monkeypatch.setattr(bridge, "send", tracking_send)

    def bridged_adapter(target_connector: Connector) -> CanvasConnectorAdapter:
        http_client = ConnectorHttpClient(
            target_connector,
            CANVAS_ALLOWLIST,
            session=bridge,
            max_attempts=1,
        )
        return CanvasConnectorAdapter(target_connector, client=http_client)

    monkeypatch.setattr("engage.connectors.services.get_adapter", bridged_adapter)

    discovered = discover_courses(connector)
    assert [course.external_id for course in discovered] == ["101", "102"]
    assert any("page=2" in url and "/accounts/self/courses" in url for url in seen_urls)

    course = track_course(connector, "101")
    job = SyncJob.objects.get(connector=connector, course=course)
    job.status = SyncJob.Status.RUNNING
    job.claimed_at = timezone.now()
    job.save(update_fields=["status", "claimed_at"])

    result = sync_course(job)
    assert result.status == "succeeded"
    assert any("page=2" in url and "/courses/101/enrollments" in url for url in seen_urls)

    course.refresh_from_db()
    assert course.space is not None
    assert course.space.kind == Organization.Kind.COURSE_SPACE
    assert course.space.name == "Canvas Foundations"

    # ObserverEnrollment (user 2005) must not be mirrored or enrolled.
    observer_id = str(USER_PROFILES["observer"]["id"])
    assert not ExternalUser.objects.filter(
        connector=connector, external_user_id=observer_id
    ).exists()
    assert not Membership.objects.filter(organization=course.space, user=observer).exists()

    # Learner is member; TeacherEnrollment instructor is officer; Ta/Designer are teaching_staff.
    assert Membership.objects.get(organization=course.space, user=learner).role == (
        Membership.Role.MEMBER
    )
    assert Membership.objects.get(organization=course.space, user=instructor).role == (
        Membership.Role.OFFICER
    )
    assert (
        Enrollment.objects.get(
            course=course, external_user__external_user_id=str(USER_PROFILES["ta"]["id"])
        ).role
        == Enrollment.Role.TEACHING_STAFF
    )
    assert (
        Enrollment.objects.get(
            course=course, external_user__external_user_id=str(USER_PROFILES["designer"]["id"])
        ).role
        == Enrollment.Role.TEACHING_STAFF
    )

    section_a = CourseGroup.objects.get(course=course, external_id="501")
    assert section_a.space is not None
    assert not CourseGroupMembership.objects.filter(
        group=section_a, enrollment__external_user__external_user_id=observer_id
    ).exists()


@pytest.mark.django_db
@pytest.mark.urls(__name__)
def test_canvas_oauth_adapter_login_flow_against_fake_canvas(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Full /auth/login -> fake_canvas -> /auth/callback flow signs in the Canvas learner."""
    monkeypatch.setenv("FAKE_CANVAS_OAUTH_SECRET", OAUTH_CLIENT_SECRET)
    provider = LoginProvider.objects.create(
        kind="canvas",
        name="Campus Canvas",
        base_url=BASE,
        internal_base_url=BASE,
        client_id=OAUTH_CLIENT_ID,
        client_secret_env="FAKE_CANVAS_OAUTH_SECRET",
    )

    def bridge_request(
        method: str,
        url: str,
        *,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        **_kwargs: Any,
    ) -> Any:
        parts = urlsplit(url)
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        extra: dict[str, str] = {}
        if headers and "Authorization" in headers:
            extra["HTTP_AUTHORIZATION"] = headers["Authorization"]
        resp = (
            client.post(target, data=data or {}, **extra)
            if method == "POST"
            else client.get(target, **extra)
        )
        mock_resp = requests.Response()
        mock_resp.status_code = resp.status_code
        mock_resp._content = resp.content
        mock_resp._content_consumed = True
        mock_resp.__enter__ = lambda self=mock_resp: self  # type: ignore[method-assign]
        mock_resp.__exit__ = lambda *a: False  # type: ignore[method-assign]
        mock_resp.close = lambda: None  # type: ignore[method-assign]
        mock_resp.iter_content = lambda _size=8192, c=resp.content: [c]  # type: ignore[method-assign]
        return mock_resp

    monkeypatch.setattr("engage.identity.adapters.canvas.requests.request", bridge_request)

    adapter = CanvasOAuthAdapter(provider)
    assert adapter.authorize_endpoint == f"{BASE}/login/oauth2/auth"

    init_res = client.get(f"/auth/login/{provider.id}/?next=/me")
    assert init_res.status_code == 302
    auth_location = init_res["Location"]
    assert auth_location.startswith(f"{BASE}/login/oauth2/auth?")

    auth_parts = urlsplit(auth_location)
    auth_res = client.post(
        f"{auth_parts.path}?{auth_parts.query}",
        {**{k: v[0] for k, v in parse_qs(auth_parts.query).items()}, "user": "learner"},
    )
    assert auth_res.status_code == 302
    callback_parts = urlsplit(auth_res["Location"])
    cb_res = client.get(f"{callback_parts.path}?{callback_parts.query}")
    assert cb_res.status_code == 302
    assert cb_res["Location"] == "/me"

    account = ProviderAccount.objects.get(
        provider=provider, external_user_id=str(USER_PROFILES["learner"]["id"])
    )
    assert account.username == USER_PROFILES["learner"]["login_id"]
    assert account.user.email == USER_PROFILES["learner"]["primary_email"]
    assert account.user.display_name == USER_PROFILES["learner"]["name"]


@pytest.mark.django_db
def test_engage_seed_fake_canvas_requires_debug_and_flag(settings: Any) -> None:
    """engage_seed_fake_canvas refuses to run when ENABLE_FAKE_CANVAS is False."""
    settings.DEBUG = True
    settings.ENABLE_FAKE_CANVAS = False
    with pytest.raises(CommandError, match="ENGAGE_TEST_FAKE_CANVAS=1"):
        call_command(SeedFakeCanvasCommand())


@pytest.mark.django_db
@pytest.mark.urls(__name__)
def test_engage_seed_fake_canvas_succeeds_without_preexported_env_vars(
    client: Client, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """engage_seed_fake_canvas defaults fake Canvas env secrets and discovers courses cleanly."""
    settings.DEBUG = True
    settings.ENABLE_FAKE_CANVAS = True
    monkeypatch.delenv("FAKE_CANVAS_OAUTH_SECRET", raising=False)
    monkeypatch.delenv("FAKE_CANVAS_API_TOKEN", raising=False)

    bridge = _bridge_session(client)

    def bridged_adapter(target_connector: Connector) -> CanvasConnectorAdapter:
        http_client = ConnectorHttpClient(
            target_connector,
            CANVAS_ALLOWLIST,
            session=bridge,
            max_attempts=1,
        )
        return CanvasConnectorAdapter(target_connector, client=http_client)

    monkeypatch.setattr("engage.connectors.services.get_adapter", bridged_adapter)
    # The test client stands in for the running backend, so there is no socket to probe.
    monkeypatch.setattr(
        "engage.fake_canvas.management.commands.engage_seed_fake_canvas._require_backend",
        lambda backend_url: None,
    )

    call_command(
        SeedFakeCanvasCommand(),
        base_url="http://testserver",
        backend_url="http://testserver",
    )

    connector = Connector.objects.get(kind=Connector.Kind.CANVAS)
    assert connector.enabled is True
    assert connector.courses.filter(external_id="101", tracked=True).exists()
    assert LoginProvider.objects.filter(kind="canvas", enabled=True).exists()


@pytest.mark.django_db
def test_engage_seed_fake_canvas_fails_before_writing_when_the_backend_is_down(
    settings: Any,
) -> None:
    """engage_seed_fake_canvas names the dev server to start and writes nothing when it is down."""
    settings.DEBUG = True
    settings.ENABLE_FAKE_CANVAS = True

    # Port 1 refuses connections, so nothing answers at the backend URL.
    with pytest.raises(CommandError, match="start the dev server first"):
        call_command(SeedFakeCanvasCommand(), backend_url="http://127.0.0.1:1")

    assert not Connector.objects.filter(kind=Connector.Kind.CANVAS).exists()
    assert not LoginProvider.objects.filter(kind="canvas").exists()


def _enrolled_user_ids(client: Client, course_id: str) -> list[int]:
    """Read every enrolment page of a fake Canvas course and return the user IDs."""
    user_ids: list[int] = []
    page = 1
    while True:
        response = client.get(
            f"/fake_canvas/api/v1/courses/{course_id}/enrollments",
            {"page": page},
            HTTP_AUTHORIZATION=f"Bearer {API_TOKEN}",
        )
        assert response.status_code == 200
        rows = response.json()
        if not rows:
            return user_ids
        user_ids.extend(row["user_id"] for row in rows)
        page += 1


@pytest.mark.urls(__name__)
def test_engage_fake_canvas_enrol_and_unenrol_change_the_enrolment_list(
    client: Client, settings: Any, tmp_path: Path
) -> None:
    """engage_fake_canvas_enrol changes the enrolments that the next request returns."""
    settings.BASE_DIR = tmp_path

    call_command(EnrolFakeCanvasCommand(), "--course", "102", "--user", "2006", "--section", "503")
    assert USER_PROFILES["student2"]["id"] in _enrolled_user_ids(client, "102")

    call_command(EnrolFakeCanvasCommand(), "--course", "101", "--user", "2001", "--remove")
    assert USER_PROFILES["learner"]["id"] not in _enrolled_user_ids(client, "101")

    # Enrolling again replaces the earlier row, so the user keeps one enrolment with the new role.
    call_command(EnrolFakeCanvasCommand(), "--course", "102", "--user", "2006", "--role", "ta")
    rows = [
        row
        for row in client.get(
            "/fake_canvas/api/v1/courses/102/enrollments",
            HTTP_AUTHORIZATION=f"Bearer {API_TOKEN}",
        ).json()
        if row["user_id"] == USER_PROFILES["student2"]["id"]
    ]
    assert [row["type"] for row in rows] == ["TaEnrollment"]

    with pytest.raises(CommandError, match="Unknown fake Canvas course"):
        call_command(EnrolFakeCanvasCommand(), "--course", "999", "--user", "2006")


def _sync_now(connector: Connector, course: Course) -> None:
    """Run one sync of the course in the foreground, as a worker claim does."""
    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    assert sync_course(job).status == "succeeded"


@pytest.mark.django_db
@pytest.mark.urls(__name__)
def test_canvas_sync_reflects_enrolment_changes_made_with_the_fake_command(
    client: Client, settings: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A second sync mirrors an enrolment added and an enrolment removed since the first."""
    settings.BASE_DIR = tmp_path
    monkeypatch.setenv("FAKE_CANVAS_OAUTH_SECRET", OAUTH_CLIENT_SECRET)
    monkeypatch.setenv("FAKE_CANVAS_API_TOKEN", API_TOKEN)
    provider = LoginProvider.objects.create(
        kind="canvas",
        name="Campus Canvas",
        base_url=BASE,
        internal_base_url=BASE,
        client_id=OAUTH_CLIENT_ID,
        client_secret_env="FAKE_CANVAS_OAUTH_SECRET",
    )
    connector = Connector.objects.create(
        kind=Connector.Kind.CANVAS,
        name="Fake Canvas",
        login_provider=provider,
        base_url=BASE,
        internal_base_url=BASE,
        client_secret_env="FAKE_CANVAS_API_TOKEN",
        create_course_spaces=True,
        create_group_spaces=True,
        course_staff_manage_spaces=True,
    )
    learner = User.objects.create_user(
        email=USER_PROFILES["learner"]["primary_email"], display_name="Clara Canvas"
    )
    student2 = User.objects.create_user(
        email=USER_PROFILES["student2"]["primary_email"], display_name="Sam Student"
    )
    for user, profile in ((learner, "learner"), (student2, "student2")):
        ProviderAccount.objects.create(
            provider=provider,
            user=user,
            external_user_id=str(USER_PROFILES[profile]["id"]),
            username=USER_PROFILES[profile]["login_id"],
        )

    bridge = _bridge_session(client)

    def bridged_adapter(target_connector: Connector) -> CanvasConnectorAdapter:
        http_client = ConnectorHttpClient(
            target_connector,
            CANVAS_ALLOWLIST,
            session=bridge,
            max_attempts=1,
        )
        return CanvasConnectorAdapter(target_connector, client=http_client)

    monkeypatch.setattr("engage.connectors.services.get_adapter", bridged_adapter)

    discover_courses(connector)
    course_101 = track_course(connector, "101")
    course_102 = track_course(connector, "102")
    _sync_now(connector, course_101)
    _sync_now(connector, course_102)
    assert Membership.objects.filter(
        organization=course_101.space, user=learner, state=Membership.State.ACTIVE
    ).exists()
    assert not Membership.objects.filter(
        organization=course_102.space, user=student2, state=Membership.State.ACTIVE
    ).exists()

    call_command(EnrolFakeCanvasCommand(), "--course", "102", "--user", "2006", "--section", "503")
    call_command(EnrolFakeCanvasCommand(), "--course", "101", "--user", "2001", "--remove")
    _sync_now(connector, course_101)
    _sync_now(connector, course_102)

    course_102.refresh_from_db()
    section_503 = CourseGroup.objects.get(course=course_102, external_id="503")
    assert Membership.objects.filter(
        organization=course_102.space, user=student2, state=Membership.State.ACTIVE
    ).exists()
    assert Membership.objects.filter(
        organization=section_503.space, user=student2, state=Membership.State.ACTIVE
    ).exists()
    assert not Membership.objects.filter(
        organization=course_101.space, user=learner, state=Membership.State.ACTIVE
    ).exists()
