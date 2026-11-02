"""Unit tests for OpenEdxConnectorAdapter."""

from __future__ import annotations

import io
import json
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests
from django.core.cache import cache

from engage.connectors.adapters.base import Capability
from engage.connectors.adapters.openedx import (
    OPENEDX_ALLOWLIST,
    OpenEdxConnectorAdapter,
)
from engage.connectors.http import ConnectorHttpClient, ConnectorHttpError
from engage.connectors.models import Connector, Course
from engage.identity.models import LoginProvider


def make_mock_response(
    status_code: int = 200,
    json_data: Any = None,
    text: str = "",
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
) -> requests.Response:
    """Create a mock requests.Response object."""
    resp = requests.Response()
    resp.status_code = status_code
    resp.headers = requests.structures.CaseInsensitiveDict(headers or {})
    if json_data is not None:
        body = json.dumps(json_data).encode("utf-8")
        resp._content = body
        resp.headers["Content-Type"] = "application/json"
        resp.raw = io.BytesIO(body)
    elif content is not None:
        resp._content = content
        resp.raw = io.BytesIO(content)
    else:
        body = text.encode("utf-8")
        resp._content = body
        resp.raw = io.BytesIO(body)
    return resp


@pytest.fixture
def test_login_provider(db: Any) -> LoginProvider:
    """Provide a test LoginProvider."""
    return LoginProvider.objects.create(
        kind="openedx",
        name="LMS Provider",
        base_url="https://lms.example.edu",
        client_id="oauth-client-id",
        client_secret_env="TEST_CLIENT_SECRET",
    )


@pytest.fixture
def connector(test_login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch) -> Connector:
    """Provide a test Connector."""
    monkeypatch.setenv("TEST_CONNECTOR_SECRET", "super-secret-token-val")
    return Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Test Open edX",
        login_provider=test_login_provider,
        base_url="https://lms.example.edu",
        internal_base_url="http://lms:8000",
        client_id="test-client-id",
        client_secret_env="TEST_CONNECTOR_SECRET",
    )


@pytest.fixture
def mock_session() -> MagicMock:
    """Provide a mock requests.Session."""
    return MagicMock(spec=requests.Session)


@pytest.fixture
def adapter(connector: Connector, mock_session: MagicMock) -> OpenEdxConnectorAdapter:
    """Provide an OpenEdxConnectorAdapter with mocked session."""
    cache.clear()
    cache.set(f"connector:{connector.id}:token", "test-bearer-token", timeout=3600)
    client = ConnectorHttpClient(
        connector=connector,
        allowlist=OPENEDX_ALLOWLIST,
        session=mock_session,
    )
    adapter_instance = OpenEdxConnectorAdapter(connector, client=client)
    # Configure client token_fetcher
    client.token_fetcher = adapter_instance.get_token
    return adapter_instance


def test_capabilities(adapter: OpenEdxConnectorAdapter) -> None:
    """Verify supported capabilities."""
    caps = adapter.capabilities()
    assert Capability.COURSE_CATALOGUE in caps
    assert Capability.ENROLLMENTS in caps
    assert Capability.COURSE_STAFF in caps
    assert Capability.GROUPS in caps
    assert Capability.USER_IDS_IN_ROSTER not in caps


def test_get_token_success(adapter: OpenEdxConnectorAdapter, mock_session: MagicMock) -> None:
    """Fetch OAuth2 token via client_credentials."""
    mock_session.request.return_value = make_mock_response(
        200,
        json_data={"access_token": "bearer-token-123", "expires_in": 36000},
    )

    token, expires_in = adapter.get_token()
    assert token == "bearer-token-123"
    assert expires_in == 36000

    assert mock_session.request.call_count == 1
    call_kwargs = mock_session.request.call_args[1]
    assert call_kwargs["method"] == "POST"
    assert call_kwargs["url"] == "http://lms:8000/oauth2/access_token"
    assert call_kwargs["data"] == {"grant_type": "client_credentials"}
    assert call_kwargs["auth"] is not None


def test_get_token_missing_secret(connector: Connector, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing client secret must raise auth_failed before I/O."""
    monkeypatch.setenv("TEST_CONNECTOR_SECRET", "")
    mock_session = MagicMock(spec=requests.Session)
    client = ConnectorHttpClient(connector, OPENEDX_ALLOWLIST, session=mock_session)
    adapter = OpenEdxConnectorAdapter(connector, client=client)

    with pytest.raises(ConnectorHttpError) as exc_info:
        adapter.get_token()
    assert exc_info.value.error_code == "auth_failed"
    assert mock_session.request.call_count == 0


def test_get_course_success(adapter: OpenEdxConnectorAdapter, mock_session: MagicMock) -> None:
    """Fetch course metadata by ID, verifying URL-encoded course key."""
    course_id = "course-v1:Engage+ENG101+Demo"
    mock_session.request.return_value = make_mock_response(
        200,
        json_data={
            "id": course_id,
            "name": "Introduction to Engagement",
            "number": "ENG101",
            "start": "2026-09-01T00:00:00Z",
            "end": "2026-12-15T23:59:59Z",
        },
    )

    course = adapter.get_course(course_id)
    assert course is not None
    assert course.external_id == course_id
    assert course.title == "Introduction to Engagement"
    assert course.short_code == "ENG101"
    assert course.starts_at is not None
    assert course.starts_at.year == 2026
    assert course.starts_at.month == 9
    assert course.ends_at is not None
    assert course.ends_at.month == 12

    # URL quoting: '+' -> '%2B', ':' -> '%3A'
    called_url = mock_session.request.call_args[1]["url"]
    assert "course-v1%3AEngage%2BENG101%2BDemo" in called_url


def test_get_course_404_returns_none(
    adapter: OpenEdxConnectorAdapter,
    mock_session: MagicMock,
) -> None:
    """Upstream 404 must return None."""
    mock_session.request.return_value = make_mock_response(404)
    course = adapter.get_course("course-v1:Missing+Course+Run")
    assert course is None


def test_iter_courses_pagination(
    adapter: OpenEdxConnectorAdapter,
    mock_session: MagicMock,
) -> None:
    """Course catalogue pagination follows next URLs."""
    page_1_data = {
        "results": [
            {"id": "course-1", "name": "Course 1", "number": "C1"},
            {"id": "course-2", "name": "Course 2", "number": "C2"},
        ],
        "pagination": {"next": "http://lms:8000/api/courses/v1/courses/?page=2&page_size=100"},
    }
    page_2_data = {
        "results": [
            {"id": "course-3", "name": "Course 3", "number": "C3"},
        ],
        "pagination": {"next": None},
    }

    mock_session.request.side_effect = [
        make_mock_response(200, json_data=page_1_data),
        make_mock_response(200, json_data=page_2_data),
    ]

    courses = list(adapter.iter_courses())
    assert len(courses) == 3
    assert [c.external_id for c in courses] == ["course-1", "course-2", "course-3"]
    assert mock_session.request.call_count == 2


def test_iter_enrollments_merging_and_roles(
    adapter: OpenEdxConnectorAdapter,
    mock_session: MagicMock,
) -> None:
    """Teaching staff and learner enrollments are merged correctly with staff taking precedence."""
    course_id = "course-v1:Engage+ENG101+Demo"

    # Responses order:
    # 1. Staff roster for "staff"
    # 2. Staff roster for "instructor"
    # 3. Enrollments list page 1 (has 'next')
    # 4. Enrollments list page 2 (no 'next')
    staff_resp = make_mock_response(
        200,
        json_data={
            "users": [
                {"username": "ta_user", "email": "ta@example.com", "name": "Teaching Assistant"},
                {"username": "merged_user", "email": "m@example.com", "name": "Merged"},
            ],
            "num_pages": 1,
        },
    )
    instructor_resp = make_mock_response(
        200,
        json_data={
            "users": [
                {"username": "prof_x", "email": "prof@example.com", "name": "Prof X"},
            ],
            "num_pages": 1,
        },
    )
    enrollments_p1 = make_mock_response(
        200,
        json_data={
            "results": [
                {"user": "learner_1", "is_active": True, "mode": "audit"},
                {"user": "learner_inactive", "is_active": False, "mode": "verified"},
                {"user": "merged_user", "is_active": False, "mode": "audit"},
            ],
            "next": "http://lms:8000/api/enrollment/v1/enrollments?cursor=p2",
        },
    )
    enrollments_p2 = make_mock_response(
        200,
        json_data={
            "results": [
                {"user": "learner_2", "is_active": True, "mode": "audit"},
            ],
            "next": None,
        },
    )

    mock_session.request.side_effect = [
        staff_resp,
        instructor_resp,
        enrollments_p1,
        enrollments_p2,
    ]

    enrollments = list(adapter.iter_enrollments(course_id))
    # Expected results:
    # learner_1 -> role: learner, is_active: True
    # learner_inactive -> role: learner, is_active: False
    # merged_user -> role: teaching_staff, is_active: True (merged from staff!)
    # learner_2 -> role: learner, is_active: True
    # ta_user -> role: teaching_staff, is_active: True (from staff roster)
    # prof_x -> role: teaching_staff, is_active: True (from instructor roster)
    by_user = {e.member.username: e for e in enrollments}

    assert len(by_user) == 6
    assert by_user["learner_1"].role == "learner"
    assert by_user["learner_1"].is_active is True

    assert by_user["learner_inactive"].role == "learner"
    assert by_user["learner_inactive"].is_active is False

    assert by_user["merged_user"].role == "teaching_staff"
    assert by_user["merged_user"].is_active is True

    assert by_user["learner_2"].role == "learner"
    assert by_user["learner_2"].is_active is True

    assert by_user["ta_user"].role == "teaching_staff"
    assert by_user["ta_user"].is_active is True

    assert by_user["prof_x"].role == "teaching_staff"
    assert by_user["prof_x"].is_active is True


def test_iter_groups_cohorts_and_teams(
    adapter: OpenEdxConnectorAdapter,
    mock_session: MagicMock,
) -> None:
    """Cohorts (bare JSON array) and teams are iterated with members."""
    course_id = "course-v1:Engage+ENG101+Demo"

    # Cohorts list (bare JSON array)
    cohorts_list_resp = make_mock_response(
        200,
        json_data=[{"id": 42, "name": "Honors Cohort"}],
    )
    # Cohort users
    cohort_users_resp = make_mock_response(
        200,
        json_data={
            "results": [
                {"username": "alice", "email": "a@example.com"},
                {"username": "bob", "email": "b@example.com"},
            ],
            "next": None,
        },
    )
    # Teams list
    teams_list_resp = make_mock_response(
        200,
        json_data={
            "results": [
                {"id": "team-blue", "name": "Blue Team"},
            ],
            "next": None,
        },
    )
    # Team memberships
    team_members_resp = make_mock_response(
        200,
        json_data={
            "results": [
                {"user": {"username": "carol"}},
                {"username": "dave"},
            ],
            "next": None,
        },
    )

    mock_session.request.side_effect = [
        cohorts_list_resp,
        cohort_users_resp,
        teams_list_resp,
        team_members_resp,
    ]

    groups = list(adapter.iter_groups(course_id))
    assert len(groups) == 2

    cohort_group = groups[0]
    assert cohort_group.kind == "cohort"
    assert cohort_group.external_id == "42"
    assert cohort_group.name == "Honors Cohort"
    assert [m.username for m in cohort_group.members] == ["alice", "bob"]

    team_group = groups[1]
    assert team_group.kind == "team"
    assert team_group.external_id == "team-blue"
    assert team_group.name == "Blue Team"
    assert [m.username for m in team_group.members] == ["carol", "dave"]


def test_resolve_user_ids_batching_and_filtering(
    adapter: OpenEdxConnectorAdapter,
    mock_session: MagicMock,
) -> None:
    """Batch username resolution in groups of 50, strictly filtering returned accounts."""
    usernames = [f"user_{i}" for i in range(55)]

    # Batch 1 response (50 items requested)
    batch_1_results = [
        {"username": f"user_{i}", "id": 1000 + i, "email": "redacted"} for i in range(50)
    ]
    # Add an unrequested account (e.g. caller's account returned by bug)
    batch_1_results.append({"username": "caller_service_account", "id": 9999})

    # Batch 2 response (5 items requested)
    batch_2_results = [{"username": f"user_{i}", "id": 1000 + i} for i in range(50, 55)]

    mock_session.request.side_effect = [
        make_mock_response(200, json_data={"results": batch_1_results}),
        make_mock_response(200, json_data={"results": batch_2_results}),
    ]

    resolved = adapter.resolve_user_ids(usernames)
    assert len(resolved) == 55
    assert resolved["user_0"] == "1000"
    assert resolved["user_49"] == "1049"
    assert resolved["user_54"] == "1054"
    # Unrequested caller account must NOT be present
    assert "caller_service_account" not in resolved
    assert mock_session.request.call_count == 2


def test_check_healthy(adapter: OpenEdxConnectorAdapter, mock_session: MagicMock) -> None:
    """check() returns empty list on healthy token and courses endpoint."""
    cache.clear()
    mock_session.request.side_effect = [
        make_mock_response(200, json_data={"access_token": "token-123", "expires_in": 3600}),
        make_mock_response(200, json_data={"results": []}),
    ]
    findings = adapter.check()
    assert findings == []


def test_check_token_failure(adapter: OpenEdxConnectorAdapter, mock_session: MagicMock) -> None:
    """check() returns finding when token acquisition fails."""
    cache.clear()
    mock_session.request.return_value = make_mock_response(401)
    findings = adapter.check()
    assert len(findings) == 1
    assert "OAuth2 authentication failed" in findings[0]


def test_check_api_failure(adapter: OpenEdxConnectorAdapter, mock_session: MagicMock) -> None:
    """check() returns finding when courses API endpoint fails."""
    cache.clear()
    mock_session.request.side_effect = [
        make_mock_response(200, json_data={"access_token": "token-123", "expires_in": 3600}),
        make_mock_response(403),
    ]
    findings = adapter.check()
    assert len(findings) == 1
    assert "Courses API check failed" in findings[0]


def test_check_reports_enrolment_403_for_tracked_course(
    connector: Connector, adapter: OpenEdxConnectorAdapter, mock_session: MagicMock
) -> None:
    """check() fetches one enrolment page for a tracked course and reports a lost permission."""
    cache.clear()
    Course.objects.create(connector=connector, external_id="course-v1:Org+C101+2026", tracked=True)
    mock_session.request.side_effect = [
        make_mock_response(200, json_data={"access_token": "token-123", "expires_in": 3600}),
        make_mock_response(200, json_data={"results": []}),
        make_mock_response(403),
    ]
    findings = adapter.check()
    assert len(findings) == 1
    assert "Enrollments API check failed: [forbidden" in findings[0]
    enrolment_call = mock_session.request.call_args_list[2].kwargs
    assert enrolment_call["url"] == "http://lms:8000/api/enrollment/v1/enrollments"
    assert enrolment_call["params"] == {"course_id": "course-v1:Org+C101+2026", "page_size": 1}


def test_iter_enrollments_forbidden_when_staff_roster_refused(
    adapter: OpenEdxConnectorAdapter, mock_session: MagicMock
) -> None:
    """A 403 on the staff roster surfaces as forbidden, so the job fails instead of guessing."""
    mock_session.request.return_value = make_mock_response(403)
    with pytest.raises(ConnectorHttpError) as exc_info:
        list(adapter.iter_enrollments("course-v1:Org+C101+2026"))
    assert exc_info.value.error_code == "forbidden"


def test_iter_enrollments_forbidden_when_enrolment_list_refused(
    adapter: OpenEdxConnectorAdapter, mock_session: MagicMock
) -> None:
    """A 403 on the enrolment list (global staff lost) surfaces as forbidden."""
    mock_session.request.side_effect = [
        make_mock_response(200, json_data={"users": []}),
        make_mock_response(200, json_data={"users": []}),
        make_mock_response(403),
    ]
    with pytest.raises(ConnectorHttpError) as exc_info:
        list(adapter.iter_enrollments("course-v1:Org+C101+2026"))
    assert exc_info.value.error_code == "forbidden"


def test_iter_courses_page_cap_stops_pagination(
    adapter: OpenEdxConnectorAdapter, mock_session: MagicMock
) -> None:
    """A pagination loop that never ends is stopped at max_pages."""
    adapter.client.max_pages = 2
    mock_session.request.return_value = make_mock_response(
        200,
        json_data={
            "results": [],
            "pagination": {"next": "https://lms.example.edu/api/courses/v1/courses/?page=2"},
        },
    )
    with pytest.raises(ConnectorHttpError) as exc_info:
        list(adapter.iter_courses())
    assert exc_info.value.error_code == "too_large"
    assert mock_session.request.call_count == 2


def test_next_link_to_foreign_host_never_receives_token(
    adapter: OpenEdxConnectorAdapter, mock_session: MagicMock
) -> None:
    """A malicious or misconfigured next link is refused before the bearer token is sent."""
    mock_session.request.return_value = make_mock_response(
        200,
        json_data={
            "results": [],
            "pagination": {"next": "https://evil.example.net/api/courses/v1/courses/?page=2"},
        },
    )
    with pytest.raises(ConnectorHttpError) as exc_info:
        list(adapter.iter_courses())
    assert exc_info.value.error_code == "forbidden"
    assert mock_session.request.call_count == 1
    assert all(
        "evil.example.net" not in c.kwargs["url"] for c in mock_session.request.call_args_list
    )
