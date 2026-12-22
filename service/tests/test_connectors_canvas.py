"""Canvas REST connector adapter tests."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests
from django.core.cache import cache
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.adapters import Capability, get_adapter
from engage.connectors.adapters.canvas import CANVAS_ALLOWLIST, CanvasConnectorAdapter
from engage.connectors.http import ConnectorHttpClient, ConnectorHttpError
from engage.connectors.models import (
    Connector,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
    SyncJob,
)
from engage.connectors.services import discover_courses, sync_course, track_course
from engage.http_guard import GuardedResponse
from engage.identity.models import LoginProvider, ProviderAccount
from engage.organizations.models import Organization

BASE_URL = "https://canvas.example.edu"
TOKEN = "institution-scoped-canvas-token"


def _response(
    payload: Any,
    *,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> requests.Response:
    """Build a buffered requests response for the connector client."""
    response = requests.Response()
    response.status_code = status
    response.headers = requests.structures.CaseInsensitiveDict(headers or {})
    response._content = json.dumps(payload).encode("utf-8")
    response.url = BASE_URL
    return response


@pytest.fixture
def connector(db: None, monkeypatch: pytest.MonkeyPatch) -> Connector:
    """Create a Canvas connector with a test-only static access token."""
    monkeypatch.setenv("TEST_CANVAS_API_TOKEN", TOKEN)
    provider = LoginProvider.objects.create(
        kind="canvas",
        name="Canvas",
        base_url=BASE_URL,
        client_id="canvas-login-client",
        client_secret_env="TEST_CANVAS_LOGIN_SECRET",
    )
    return Connector.objects.create(
        kind=Connector.Kind.CANVAS,
        name="Canvas",
        login_provider=provider,
        base_url=BASE_URL,
        client_secret_env="TEST_CANVAS_API_TOKEN",
    )


@pytest.fixture
def session() -> MagicMock:
    """Return a requests session mock."""
    return MagicMock(spec=requests.Session)


@pytest.fixture
def adapter(connector: Connector, session: MagicMock) -> CanvasConnectorAdapter:
    """Return a Canvas adapter using the mocked HTTP session."""
    client = ConnectorHttpClient(
        connector,
        CANVAS_ALLOWLIST,
        session=session,
        max_attempts=1,
    )
    return CanvasConnectorAdapter(connector, client=client)


def test_registry_capabilities_and_static_bearer_without_cache(
    connector: Connector,
    adapter: CanvasConnectorAdapter,
    session: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Canvas dispatch has roster IDs but no LTI ID capability or cached bearer token."""
    session.request.return_value = _response(
        {
            "id": 123,
            "name": "Canvas course",
            "course_code": "BIO-100",
            "workflow_state": "available",
        }
    )
    monkeypatch.setattr(cache, "get", MagicMock(side_effect=AssertionError("cache read")))
    monkeypatch.setattr(cache, "set", MagicMock(side_effect=AssertionError("cache write")))

    built = get_adapter(connector)
    assert isinstance(built, CanvasConnectorAdapter)
    assert built.capabilities() == frozenset(
        {
            Capability.COURSE_CATALOGUE,
            Capability.ENROLLMENTS,
            Capability.COURSE_STAFF,
            Capability.GROUPS,
            Capability.USER_IDS_IN_ROSTER,
        }
    )
    assert Capability.LTI_SUBJECT_IS_USER_ID not in built.capabilities()
    assert adapter.get_course("123") is not None
    kwargs = session.request.call_args.kwargs
    assert kwargs["headers"]["Authorization"] == f"Bearer {TOKEN}"


def test_allowlist_and_course_id_validation_reject_path_injection(
    adapter: CanvasConnectorAdapter, session: MagicMock
) -> None:
    """Invalid IDs and unrelated Canvas routes are refused before network I/O."""
    with pytest.raises(ConnectorHttpError) as exc_info:
        adapter.get_course("12/../../users")
    assert exc_info.value.error_code == "invalid_payload"

    with pytest.raises(ConnectorHttpError) as exc_info:
        adapter.client.get("/api/v1/courses/12/enrollments/../users")
    assert exc_info.value.error_code == "forbidden"
    assert session.request.call_count == 0


def test_iter_courses_paginates_same_origin_and_maps_term_dates(
    adapter: CanvasConnectorAdapter, session: MagicMock
) -> None:
    """Course pages use RFC 8288 next links, drop params on continuation, and skip deleted rows."""
    adapter.connector.external_account_id = "account:42_1"
    next_url = f"{BASE_URL}/api/v1/accounts/account:42_1/courses?page=2"
    session.request.side_effect = [
        _response(
            [
                {
                    "id": 101,
                    "name": "Biology",
                    "course_code": "BIO-101",
                    "workflow_state": "available",
                    "term": {
                        "start_at": "2026-01-01T00:00:00Z",
                        "end_at": "2026-04-01T00:00:00Z",
                    },
                },
                {"id": 102, "workflow_state": "deleted"},
            ],
            headers={"Link": f'<{next_url}>; rel="next"'},
        ),
        _response(
            [
                {
                    "id": 103,
                    "name": "Chemistry",
                    "course_code": "CHEM-1",
                    "start_at": "2026-02-02T00:00:00+00:00",
                    "end_at": "2026-06-01T00:00:00+00:00",
                }
            ]
        ),
    ]

    courses = list(adapter.iter_courses())

    assert [course.external_id for course in courses] == ["101", "103"]
    assert courses[0].short_code == "BIO-101"
    assert courses[0].starts_at is not None and courses[0].starts_at.year == 2026
    assert courses[1].starts_at is not None and courses[1].starts_at.month == 2
    first, second = (call.kwargs for call in session.request.call_args_list)
    assert first["url"] == f"{BASE_URL}/api/v1/accounts/account:42_1/courses"
    assert first["params"] == {"include[]": "term", "per_page": 100}
    assert second["url"] == next_url
    assert second["params"] is None
    assert first["headers"]["Authorization"] == second["headers"]["Authorization"]


def test_iter_courses_rejects_cross_origin_next_link(
    adapter: CanvasConnectorAdapter, session: MagicMock
) -> None:
    """A pagination link cannot send the institutional Bearer token to another host."""
    session.request.return_value = _response(
        [], headers={"Link": '<https://attacker.example/api/v1/courses?page=2>; rel="next"'}
    )

    with pytest.raises(ConnectorHttpError) as exc_info:
        list(adapter.iter_courses())

    assert exc_info.value.error_code == "forbidden"
    assert session.request.call_count == 1


def test_iter_courses_detects_pagination_cycles(
    adapter: CanvasConnectorAdapter, session: MagicMock
) -> None:
    """Repeated absolute next links stop after the repeated page is seen."""
    next_url = f"{BASE_URL}/api/v1/accounts/self/courses?page=2"
    session.request.side_effect = [
        _response([], headers={"Link": f'<{next_url}>; rel="next"'}),
        _response([], headers={"Link": f'<{next_url}>; rel="next"'}),
    ]

    with pytest.raises(ConnectorHttpError) as exc_info:
        list(adapter.iter_courses())

    assert exc_info.value.error_code == "invalid_payload"
    assert session.request.call_count == 2


def test_get_course_returns_none_only_for_missing_or_deleted_course(
    adapter: CanvasConnectorAdapter, session: MagicMock
) -> None:
    """Missing and deleted courses return None while authorization failures stay errors."""
    session.request.return_value = _response({}, status=404)
    assert adapter.get_course("404") is None

    session.request.return_value = _response({"id": 12, "workflow_state": "deleted"})
    assert adapter.get_course("12") is None

    session.request.return_value = _response({}, status=403)
    with pytest.raises(ConnectorHttpError) as exc_info:
        adapter.get_course("12")
    assert exc_info.value.error_code == "forbidden"


def test_enrollments_map_roles_activity_and_active_section_members(
    adapter: CanvasConnectorAdapter, session: MagicMock, settings: Any
) -> None:
    """Roster roles use Canvas IDs and sections include only active non-observer members."""
    settings.ENGAGE_SYNC_MAX_ENROLLMENTS = 6
    session.request.side_effect = [
        _response(
            [
                {
                    "type": "StudentEnrollment",
                    "user_id": 1,
                    "course_section_id": 10,
                    "enrollment_state": "active",
                    "user": {"login_id": " student.one "},
                },
                {
                    "type": "TeacherEnrollment",
                    "user_id": 2,
                    "course_section_id": 10,
                    "workflow_state": "active",
                    "user": {"name": "Teacher Two"},
                },
                {
                    "type": "ObserverEnrollment",
                    "user_id": 3,
                    "course_section_id": 10,
                    "enrollment_state": "active",
                },
                {
                    "type": "DesignerEnrollment",
                    "user_id": 4,
                    "course_section_id": 10,
                    "enrollment_state": "completed",
                },
                {
                    "type": "TaEnrollment",
                    "user_id": 5,
                    "course_section_id": 10,
                    "enrollment_state": "active",
                    "workflow_state": "concluded",
                },
                {
                    "type": "StudentEnrollment",
                    "user_id": 6,
                    "course_section_id": 11,
                    "enrollment_state": "inactive",
                },
            ]
        ),
        _response([{"id": 10, "name": "Section A"}, {"id": 11, "name": "Section B"}]),
    ]

    enrollments = list(adapter.iter_enrollments("55"))
    groups = list(adapter.iter_groups("55"))

    assert [enrollment.member.external_user_id for enrollment in enrollments] == [
        "1",
        "2",
        "4",
        "5",
        "6",
    ]
    assert [enrollment.role for enrollment in enrollments] == [
        "learner",
        "teaching_staff",
        "teaching_staff",
        "teaching_staff",
        "learner",
    ]
    assert [enrollment.is_active for enrollment in enrollments] == [True, True, False, False, False]
    assert enrollments[0].member.username == "student.one"
    assert enrollments[1].member.username == ""
    assert groups[0].kind == "section"
    assert [member.external_user_id for member in groups[0].members] == ["1", "2"]
    assert groups[1].members == ()
    assert session.request.call_count == 2


def test_enrollment_and_section_pages_follow_next_links(
    adapter: CanvasConnectorAdapter, session: MagicMock, settings: Any
) -> None:
    """Enrollment and section endpoints each follow their own same-origin Link pages."""
    settings.ENGAGE_SYNC_MAX_ENROLLMENTS = 1000
    enrollment_next = f"{BASE_URL}/api/v1/courses/88/enrollments?page=2"
    section_next = f"{BASE_URL}/api/v1/courses/88/sections?page=2"
    session.request.side_effect = [
        _response(
            [
                {
                    "type": "StudentEnrollment",
                    "user_id": 1,
                    "course_section_id": 10,
                    "enrollment_state": "active",
                }
            ],
            headers={"Link": f'<{enrollment_next}>; rel="next"'},
        ),
        _response(
            [
                {
                    "type": "TeacherEnrollment",
                    "user_id": 2,
                    "course_section_id": 11,
                    "enrollment_state": "active",
                }
            ]
        ),
        _response(
            [{"id": 10, "name": "Section A"}],
            headers={"Link": f'<{section_next}>; rel="next"'},
        ),
        _response([{"id": 11, "name": "Section B"}]),
    ]

    enrollments = list(adapter.iter_enrollments("88"))
    groups = list(adapter.iter_groups("88"))

    assert [row.member.external_user_id for row in enrollments] == ["1", "2"]
    assert [group.external_id for group in groups] == ["10", "11"]
    assert [group.members[0].external_user_id for group in groups] == ["1", "2"]
    first, second, third, fourth = (call.kwargs for call in session.request.call_args_list)
    assert first["params"] == {"per_page": 100}
    assert second["url"] == enrollment_next and second["params"] is None
    assert third["params"] == {"per_page": 100}
    assert fourth["url"] == section_next and fourth["params"] is None


def test_enrollment_page_cap_fails_closed(
    adapter: CanvasConnectorAdapter, session: MagicMock, settings: Any
) -> None:
    """Pagination stops at client.max_pages and oversized valid rosters fail with too_large."""
    adapter.client.max_pages = 2
    session.request.side_effect = [
        _response(
            [], headers={"Link": f'<{BASE_URL}/api/v1/courses/1/enrollments?page=2>; rel="next"'}
        ),
        _response(
            [], headers={"Link": f'<{BASE_URL}/api/v1/courses/1/enrollments?page=3>; rel="next"'}
        ),
    ]

    with pytest.raises(ConnectorHttpError) as exc_info:
        list(adapter.iter_enrollments("1"))

    assert exc_info.value.error_code == "too_large"
    assert session.request.call_count == 2

    settings.ENGAGE_SYNC_MAX_ENROLLMENTS = 1
    session.request.side_effect = None
    session.request.return_value = _response(
        [
            {"type": "StudentEnrollment", "user_id": 10, "enrollment_state": "active"},
            {"type": "StudentEnrollment", "user_id": 11, "enrollment_state": "active"},
        ]
    )
    with pytest.raises(ConnectorHttpError) as enroll_exc:
        list(adapter.iter_enrollments("2"))
    assert enroll_exc.value.error_code == "too_large"

    with pytest.raises(ConnectorHttpError) as group_exc:
        list(adapter.iter_groups("2"))
    assert group_exc.value.error_code == "too_large"


def test_enrollments_observer_heavy_multipage_succeeds(
    adapter: CanvasConnectorAdapter, session: MagicMock, settings: Any
) -> None:
    """Observer-heavy multi-page rosters do not trigger false too_large errors."""
    settings.ENGAGE_SYNC_MAX_ENROLLMENTS = 2
    page2 = f"{BASE_URL}/api/v1/courses/77/enrollments?page=2"
    session.request.side_effect = [
        _response(
            [
                {
                    "type": "ObserverEnrollment",
                    "user_id": 900 + idx,
                    "enrollment_state": "active",
                }
                for idx in range(10)
            ],
            headers={"Link": f'<{page2}>; rel="next"'},
        ),
        _response(
            [
                {"type": "StudentEnrollment", "user_id": 1, "enrollment_state": "active"},
                {"type": "StudentEnrollment", "user_id": 2, "enrollment_state": "active"},
            ]
        ),
    ]

    enrollments = list(adapter.iter_enrollments("77"))
    assert [row.member.external_user_id for row in enrollments] == ["1", "2"]
    assert session.request.call_count == 2


def test_iter_courses_internal_base_url_accepts_public_link_origin(
    connector: Connector, session: MagicMock
) -> None:
    """When internal_base_url is set, public base_url Link headers are accepted and rewritten."""
    connector.internal_base_url = "http://canvas.internal:8080"
    connector.save(update_fields=["internal_base_url"])
    client = ConnectorHttpClient(connector, CANVAS_ALLOWLIST, session=session, max_attempts=1)
    internal_adapter = CanvasConnectorAdapter(connector, client=client)

    public_next = f"{BASE_URL}/api/v1/accounts/self/courses?page=2"
    session.request.side_effect = [
        _response(
            [{"id": 10, "name": "Course 10", "course_code": "C10"}],
            headers={"Link": f'<{public_next}>; rel="next"'},
        ),
        _response([{"id": 11, "name": "Course 11", "course_code": "C11"}]),
    ]

    courses = list(internal_adapter.iter_courses())

    assert [c.external_id for c in courses] == ["10", "11"]
    first, second = (call.kwargs for call in session.request.call_args_list)
    assert first["url"] == "http://canvas.internal:8080/api/v1/accounts/self/courses"
    assert second["url"] == "http://canvas.internal:8080/api/v1/accounts/self/courses?page=2"


@pytest.mark.parametrize(
    "bad_link",
    [
        f"{BASE_URL}/api/v1/accounts/self/courses?page=2#",
        f"{BASE_URL}/api/v1/accounts/self/courses?page=2#section",
        "//attacker.example/api/v1/accounts/self/courses?page=2",
        f"{BASE_URL}//other/api/v1/courses/1",
        "https://user@canvas.example.edu/api/v1/accounts/self/courses?page=2",
        f"{BASE_URL}/api/v1/users/1",
    ],
)
def test_iter_courses_rejects_unsafe_or_disallowed_next_links(
    adapter: CanvasConnectorAdapter, session: MagicMock, bad_link: str
) -> None:
    """Fragments (including bare #), // hosts, userinfo, and disallowed paths fail."""
    session.request.return_value = _response([], headers={"Link": f'<{bad_link}>; rel="next"'})

    with pytest.raises(ConnectorHttpError) as exc_info:
        list(adapter.iter_courses())

    assert exc_info.value.error_code == "forbidden"
    assert session.request.call_count == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad_link",
    [
        "https://shared.example/sub//other/api/v1/courses/1",
        "https://shared.example/other/api/v1/accounts/self/courses?page=2",
        "https://shared.example/api/v1/accounts/self/courses?page=2",
    ],
)
def test_iter_courses_prefixed_connector_rejects_double_slash_and_cross_prefix_links(
    connector: Connector, session: MagicMock, bad_link: str
) -> None:
    """A path-prefixed connector rejects // relative bypasses and links outside its prefix."""
    connector.base_url = "https://shared.example/sub"
    connector.save(update_fields=["base_url"])
    client = ConnectorHttpClient(connector, CANVAS_ALLOWLIST, session=session, max_attempts=1)
    prefixed_adapter = CanvasConnectorAdapter(connector, client=client)
    session.request.return_value = _response([], headers={"Link": f'<{bad_link}>; rel="next"'})

    with pytest.raises(ConnectorHttpError) as exc_info:
        list(prefixed_adapter.iter_courses())

    assert exc_info.value.error_code == "forbidden"
    assert session.request.call_count == 1


def test_iter_courses_normalizes_cycle_across_public_and_internal_base_urls(
    connector: Connector, session: MagicMock
) -> None:
    """A cycle back to the initial page using the public base_url stops without an extra request."""
    connector.internal_base_url = "http://canvas.internal:8080/sub"
    connector.base_url = "https://canvas.example.edu/sub"
    connector.save(update_fields=["internal_base_url", "base_url"])
    client = ConnectorHttpClient(connector, CANVAS_ALLOWLIST, session=session, max_attempts=1)
    internal_adapter = CanvasConnectorAdapter(connector, client=client)
    public_page1 = "https://canvas.example.edu/sub/api/v1/accounts/self/courses?include%5B%5D=term&per_page=100"
    session.request.return_value = _response(
        [], headers={"Link": f'<{public_page1}>; rel="next"'}
    )

    with pytest.raises(ConnectorHttpError) as exc_info:
        list(internal_adapter.iter_courses())

    assert exc_info.value.error_code == "invalid_payload"
    assert session.request.call_count == 1


def test_get_course_401_and_check_diagnostics(
    adapter: CanvasConnectorAdapter, session: MagicMock
) -> None:
    """401 maps to auth_failed, and check() returns [] on success or safe error code on failure."""
    session.request.return_value = _response({}, status=401)
    with pytest.raises(ConnectorHttpError) as exc_info:
        adapter.get_course("12")
    assert exc_info.value.error_code == "auth_failed"

    session.request.return_value = _response([{"id": 1, "name": "Course"}])
    assert adapter.check() == []

    session.request.return_value = _response({}, status=401)
    assert adapter.check() == ["Canvas API check failed: auth_failed"]


@pytest.mark.django_db
@pytest.mark.parametrize("target_base", ["https://169.254.169.254", "https://127.0.0.1"])
def test_canvas_connector_guarded_ssrf_refusal(
    monkeypatch: pytest.MonkeyPatch, target_base: str
) -> None:
    """An unmocked CanvasConnectorAdapter refuses private/metadata IPs."""
    monkeypatch.setenv("CANVAS_SSRF_TOKEN", "ssrf-token")
    conn = Connector.objects.create(
        kind=Connector.Kind.CANVAS,
        name=f"SSRF {target_base}",
        base_url=target_base,
        client_secret_env="CANVAS_SSRF_TOKEN",
    )
    built = CanvasConnectorAdapter(conn)
    with (
        patch("engage.http_guard._connection_pool") as mock_pool,
        pytest.raises(ConnectorHttpError) as exc_info,
    ):
        built.get_course("1")
    assert exc_info.value.error_code == "forbidden"
    assert mock_pool.call_count == 0


@pytest.mark.django_db
def test_canvas_discover_and_sync_course_end_to_end_without_pii_username(
    connector: Connector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end discover + sync creates spaces, sections, links, and omits name PII."""
    connector.internal_base_url = "http://canvas.internal"
    connector.create_course_spaces = True
    connector.create_group_spaces = True
    connector.save(
        update_fields=["internal_base_url", "create_course_spaces", "create_group_spaces"]
    )

    known_user = User.objects.create_user(email="known@example.edu", display_name="Known User")
    ProviderAccount.objects.create(
        provider=connector.login_provider,
        external_user_id="101",
        user=known_user,
        username="known.login",
    )

    def fake_answer(method: str, url: str) -> requests.Response:
        assert method == "GET"
        url = url.split("?")[0]
        if url.endswith("/api/v1/accounts/self/courses"):
            return _response(
                [{"id": 500, "name": "Physics 101", "course_code": "PHYS-101"}]
            )
        if url.endswith("/api/v1/courses/500"):
            return _response(
                {"id": 500, "name": "Physics 101", "course_code": "PHYS-101"}
            )
        if url.endswith("/api/v1/courses/500/enrollments"):
            return _response(
                [
                    {
                        "type": "StudentEnrollment",
                        "user_id": 101,
                        "course_section_id": 20,
                        "enrollment_state": "active",
                        "user": {"login_id": "known.login", "name": "Known Full Name"},
                    },
                    {
                        "type": "TeacherEnrollment",
                        "user_id": 102,
                        "course_section_id": 20,
                        "enrollment_state": "active",
                        "user": {"name": "Private Display Name"},
                    },
                ]
            )
        if url.endswith("/api/v1/courses/500/sections"):
            return _response([{"id": 20, "name": "Lab A"}])
        raise AssertionError(f"Unexpected URL: {url}")

    def fake_guarded_request(method: str, url: str, **_kwargs: Any) -> GuardedResponse:
        return GuardedResponse(200, fake_answer(method, url).content, {})

    monkeypatch.setattr("engage.connectors.http.guarded_request", fake_guarded_request)

    discovered = discover_courses(connector)
    assert len(discovered) == 1
    course = track_course(connector, discovered[0].external_id)
    job = SyncJob.objects.get(connector=connector, course=course)
    job.status = SyncJob.Status.RUNNING
    job.claimed_at = timezone.now()
    job.save(update_fields=["status", "claimed_at"])

    result = sync_course(job)
    assert result.status == "succeeded"
    course.refresh_from_db()
    assert course.space is not None
    assert course.space.kind == Organization.Kind.COURSE_SPACE

    ext_known = ExternalUser.objects.get(connector=connector, external_user_id="101")
    ext_teacher = ExternalUser.objects.get(connector=connector, external_user_id="102")
    assert ext_known.user == known_user
    assert ext_known.username == "known.login"
    assert ext_teacher.user is None
    assert ext_teacher.username == ""

    assert Enrollment.objects.filter(course=course, is_active=True).count() == 2
    section = CourseGroup.objects.get(
        course=course, external_id="20", kind=CourseGroup.Kind.SECTION
    )
    assert section.space is not None
    assert CourseGroupMembership.objects.filter(group=section).count() == 2
