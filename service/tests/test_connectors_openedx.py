"""Unit tests for OpenEdxConnectorAdapter."""

from __future__ import annotations

import io
import json
import urllib.parse
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests
from django.core.cache import cache

from engage.connectors.adapters.base import Capability
from engage.connectors.adapters.openedx import (
    OPENEDX_ALLOWLIST,
    OpenEdxConnectorAdapter,
    token_type_for_path,
)
from engage.connectors.http import (
    TOKEN_TYPE_BEARER,
    TOKEN_TYPE_JWT,
    ConnectorHttpClient,
    ConnectorHttpError,
    endpoint_template,
)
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


def role_roster_body(
    course_id: str, rolename: str, members: list[dict[str, Any]], num_pages: int = 1
) -> dict[str, Any]:
    """Build a role-members body in the shape ListCourseRoleMembersView returns.

    The members sit under the role name, with ``count``, ``num_pages`` and ``current_page``
    beside them. The LMS never answers with a ``users`` or ``results`` key.
    """
    return {
        "course_id": course_id,
        rolename: members,
        "count": len(members),
        "num_pages": num_pages,
        "current_page": 1,
    }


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
    client = ConnectorHttpClient(
        connector=connector,
        allowlist=OPENEDX_ALLOWLIST,
        session=mock_session,
    )
    # Seed both token types so no test consumes a mocked response as a token request.
    cache.set(client._token_cache_key(TOKEN_TYPE_BEARER), "test-bearer-token", timeout=3600)
    cache.set(client._token_cache_key(TOKEN_TYPE_JWT), "test-jwt-token", timeout=3600)
    return OpenEdxConnectorAdapter(connector, client=client)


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


def test_course_dates_without_an_offset_are_utc(
    adapter: OpenEdxConnectorAdapter, mock_session: MagicMock
) -> None:
    """Without an offset Django would read them in the campus time zone when it saves them."""
    mock_session.request.return_value = make_mock_response(
        200, json_data={"id": "course-v1:a+b+c", "name": "Course", "start": "2026-09-01T00:00:00"}
    )

    course = adapter.get_course("course-v1:a+b+c")

    assert course is not None
    assert course.starts_at == datetime(2026, 9, 1, tzinfo=UTC)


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
        json_data=role_roster_body(
            course_id,
            "staff",
            [
                {"username": "ta_user", "email": "ta@example.com", "first_name": "Ta"},
                {"username": "merged_user", "email": "m@example.com", "last_name": "Merged"},
            ],
        ),
    )
    instructor_resp = make_mock_response(
        200,
        json_data=role_roster_body(
            course_id,
            "instructor",
            [{"username": "prof_x", "email": "prof@example.com", "first_name": "Prof"}],
        ),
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


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            {
                "course_id": "course-v1:Engage+ENG101+Demo",
                "instructor": [{"username": "x"}],
                "num_pages": 1,
            },
            id="other-role-key",
        ),
        pytest.param({"users": [{"username": "x"}], "num_pages": 1}, id="legacy-users-key"),
        pytest.param({"results": [{"username": "x"}], "next": None}, id="legacy-results-key"),
        pytest.param([{"username": "x"}], id="bare-list"),
    ],
)
def test_iter_enrollments_refuses_a_role_payload_without_its_role_key(
    adapter: OpenEdxConnectorAdapter, mock_session: MagicMock, body: Any
) -> None:
    """The LMS keys role members by role name. A payload without that key fails the job.

    The earlier reader took ``users``/``results`` and read every missing key as no staff, so
    officers were demoted without an error. A missing key is now invalid_payload.
    """
    mock_session.request.side_effect = [make_mock_response(200, json_data=body)]
    with pytest.raises(ConnectorHttpError) as exc_info:
        list(adapter.iter_enrollments(COURSE_ID))
    assert exc_info.value.error_code == "invalid_payload"
    assert mock_session.request.call_count == 1


def test_iter_enrollments_pages_role_members_by_num_pages(
    adapter: OpenEdxConnectorAdapter, mock_session: MagicMock
) -> None:
    """A role roster that spans two pages is read on both, and page 2 is requested as page=2."""
    staff_p1 = make_mock_response(
        200,
        json_data={
            "course_id": COURSE_ID,
            "staff": [{"username": "ta1"}],
            "count": 2,
            "num_pages": 2,
            "current_page": 1,
        },
    )
    staff_p2 = make_mock_response(
        200,
        json_data={
            "course_id": COURSE_ID,
            "staff": [{"username": "ta2"}],
            "count": 2,
            "num_pages": 2,
            "current_page": 2,
        },
    )
    instructor = make_mock_response(200, json_data=role_roster_body(COURSE_ID, "instructor", []))
    enrollments = make_mock_response(
        200,
        json_data={"results": [{"user": "ta1"}, {"user": "ta2"}], "next": None},
    )
    mock_session.request.side_effect = [staff_p1, staff_p2, instructor, enrollments]

    roles = {e.member.username: e.role for e in adapter.iter_enrollments(COURSE_ID)}

    assert roles == {"ta1": "teaching_staff", "ta2": "teaching_staff"}
    staff_calls = mock_session.request.call_args_list[:2]
    assert [c.kwargs["json"] for c in staff_calls] == [
        {"rolename": "staff", "page": 1, "page_size": 100},
        {"rolename": "staff", "page": 2, "page_size": 100},
    ]


def test_iter_enrollments_reads_one_role_page_when_num_pages_is_absent(
    adapter: OpenEdxConnectorAdapter, mock_session: MagicMock
) -> None:
    """Without num_pages the roster is one page. The reader does not guess a next page."""
    staff = make_mock_response(200, json_data={"course_id": COURSE_ID, "staff": []})
    instructor = make_mock_response(200, json_data={"course_id": COURSE_ID, "instructor": []})
    enrollments = make_mock_response(200, json_data={"results": [], "next": None})
    mock_session.request.side_effect = [staff, instructor, enrollments]

    assert list(adapter.iter_enrollments(COURSE_ID)) == []
    role_calls = [
        c
        for c in mock_session.request.call_args_list
        if "list_course_role_members" in c.kwargs["url"]
    ]
    assert len(role_calls) == 2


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
        make_mock_response(200, json_data={"access_token": "jwt-123", "expires_in": 3600}),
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
        make_mock_response(200, json_data={"access_token": "jwt-123", "expires_in": 3600}),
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
        make_mock_response(200, json_data={"access_token": "jwt-123", "expires_in": 3600}),
        make_mock_response(200, json_data={"results": []}),
        make_mock_response(403),
    ]
    findings = adapter.check()
    assert len(findings) == 1
    assert "Enrollments API check failed: [forbidden" in findings[0]
    enrolment_call = mock_session.request.call_args_list[3].kwargs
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
        make_mock_response(200, json_data=role_roster_body(COURSE_ID, "staff", [])),
        make_mock_response(200, json_data=role_roster_body(COURSE_ID, "instructor", [])),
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


COURSE_ID = "course-v1:Engage+ENG101+Demo"
ROLE_MEMBERS_PATH = (
    "/courses/course-v1%3AEngage%2BENG101%2BDemo/instructor/api/list_course_role_members"
)
JWT_ISSUED = "jwt-issued-1"
OPAQUE_ISSUED = "opaque-issued-1"


class FakeOpenEdxLms:
    """Answers the adapter's calls like the Verawood LMS, and records each Authorization header.

    Tokens are issued by the token endpoint. A path in ``reject_once`` gets a 401 the first
    time it is called with that exact Authorization header, which models an expired token.
    """

    def __init__(self) -> None:
        """Start with no recorded calls and no rejections."""
        self.calls: list[tuple[str, str, str]] = []
        self.token_requests: list[str] = []
        self.reject_once: set[str] = set()

    def __call__(self, **kwargs: Any) -> requests.Response:
        """Serve one request made through the mocked requests.Session."""
        url: str = kwargs["url"]
        method: str = kwargs["method"]
        parsed = urllib.parse.urlsplit(url)
        path = parsed.path
        if path == "/oauth2/access_token":
            form = kwargs["data"]
            if form.get("token_type") == "jwt":
                self.token_requests.append(TOKEN_TYPE_JWT)
                return make_mock_response(
                    200,
                    json_data={"access_token": JWT_ISSUED, "token_type": "JWT", "expires_in": 3600},
                )
            self.token_requests.append(TOKEN_TYPE_BEARER)
            return make_mock_response(
                200,
                json_data={
                    "access_token": OPAQUE_ISSUED,
                    "token_type": "Bearer",
                    "expires_in": 3600,
                },
            )

        authorization = (kwargs.get("headers") or {}).get("Authorization", "")
        self.calls.append((method, endpoint_template(method, url), authorization))
        if authorization in self.reject_once:
            self.reject_once.discard(authorization)
            return make_mock_response(401)

        if method == "POST" and path.endswith("/instructor/api/list_course_role_members"):
            # Like the LMS: the members sit under the requested role name.
            rolename = kwargs["json"]["rolename"]
            members = [{"username": "staff1"}] if rolename == "staff" else []
            return make_mock_response(200, json_data=role_roster_body(COURSE_ID, rolename, members))
        if path.startswith("/api/courses/v1/courses/"):
            return make_mock_response(
                200, json_data={"id": COURSE_ID, "name": "Demo", "number": "ENG101"}
            )
        if path == "/api/enrollment/v1/enrollments":
            return make_mock_response(
                200, json_data={"results": [{"user": "learner1", "is_active": True}], "next": None}
            )
        if path.startswith("/api/cohorts/v1/courses/") and path.endswith("/cohorts/"):
            return make_mock_response(200, json_data=[{"id": 7, "name": "Cohort A"}])
        if path.startswith("/api/cohorts/v1/courses/") and path.endswith("/users/"):
            return make_mock_response(
                200, json_data={"results": [{"username": "learner1"}], "num_pages": 1}
            )
        if path == "/api/team/v0/teams/":
            if "page=2" in url:
                return make_mock_response(
                    200, json_data={"results": [{"id": "t2", "name": "Team 2"}], "next": None}
                )
            return make_mock_response(
                200,
                json_data={
                    "results": [{"id": "t1", "name": "Team 1"}],
                    "next": f"http://lms:8000/api/team/v0/teams/?course_id={COURSE_ID}&page=2",
                },
            )
        if path == "/api/team/v0/team_membership/":
            return make_mock_response(
                200, json_data={"results": [{"user": {"username": "learner1"}}], "next": None}
            )
        if path == "/api/user/v1/accounts":
            return make_mock_response(200, json_data=[{"id": 42, "username": "learner1"}])
        raise AssertionError(f"unexpected request {method} {url}")


@pytest.fixture
def fake_lms(adapter: OpenEdxConnectorAdapter, mock_session: MagicMock) -> FakeOpenEdxLms:
    """Route the mocked session through FakeOpenEdxLms, with no cached tokens."""
    cache.clear()
    lms = FakeOpenEdxLms()
    mock_session.request.side_effect = lms
    return lms


def test_token_type_policy_per_path() -> None:
    """Teams paths take opaque Bearer tokens. Every other Open edX path takes JWT."""
    assert token_type_for_path("/api/team/v0/teams/") == TOKEN_TYPE_BEARER
    assert token_type_for_path("/api/team/v0/team_membership/") == TOKEN_TYPE_BEARER
    assert token_type_for_path("/api/courses/v1/courses/course-v1%3AX%2BY%2BZ") == TOKEN_TYPE_JWT
    assert token_type_for_path("/api/enrollment/v1/enrollments") == TOKEN_TYPE_JWT
    assert token_type_for_path(ROLE_MEMBERS_PATH) == TOKEN_TYPE_JWT
    assert token_type_for_path("/api/cohorts/v1/courses/x/cohorts/") == TOKEN_TYPE_JWT
    assert token_type_for_path("/api/user/v1/accounts") == TOKEN_TYPE_JWT
    # A lookalike path is not a Teams path.
    assert token_type_for_path("/api/team/v0/teams_export") == TOKEN_TYPE_JWT


def test_every_endpoint_sends_the_scheme_it_accepts(
    adapter: OpenEdxConnectorAdapter, fake_lms: FakeOpenEdxLms
) -> None:
    """Each endpoint family gets the expected scheme, and the token types are fetched once each."""
    assert adapter.get_course(COURSE_ID) is not None
    assert list(adapter.iter_enrollments(COURSE_ID))
    assert list(adapter.iter_groups(COURSE_ID))
    assert adapter.resolve_user_ids(["learner1"]) == {"learner1": "42"}

    expected = {
        "GET /api/courses/v1/courses/{course_key}": "JWT",
        "GET /api/enrollment/v1/enrollments": "JWT",
        "POST /courses/{course_key}/instructor/api/list_course_role_members": "JWT",
        "GET /api/cohorts/v1/courses/{course_key}/cohorts/": "JWT",
        "GET /api/cohorts/v1/courses/{course_key}/cohorts/{id}/users/": "JWT",
        "GET /api/team/v0/teams/": "Bearer",
        "GET /api/team/v0/team_membership/": "Bearer",
        "GET /api/user/v1/accounts": "JWT",
    }
    observed: dict[str, set[str]] = {}
    for _method, endpoint, authorization in fake_lms.calls:
        observed.setdefault(endpoint, set()).add(authorization.split(" ", 1)[0])
    assert observed == {endpoint: {scheme} for endpoint, scheme in expected.items()}
    # The header carries the token of its own type, not the other one.
    assert {auth for _m, _e, auth in fake_lms.calls if auth.startswith("Bearer ")} == {
        f"Bearer {OPAQUE_ISSUED}"
    }
    assert {auth for _m, _e, auth in fake_lms.calls if auth.startswith("JWT ")} == {
        f"JWT {JWT_ISSUED}"
    }
    assert sorted(fake_lms.token_requests) == [TOKEN_TYPE_BEARER, TOKEN_TYPE_JWT]


def test_jwt_401_refreshes_only_the_jwt(
    adapter: OpenEdxConnectorAdapter, fake_lms: FakeOpenEdxLms
) -> None:
    """An expired JWT is replaced on its own, and the cached opaque token is left alone."""
    cache.set(adapter.client._token_cache_key(TOKEN_TYPE_JWT), "jwt-expired", timeout=3600)
    cache.set(adapter.client._token_cache_key(TOKEN_TYPE_BEARER), "opaque-live", timeout=3600)
    fake_lms.reject_once.add("JWT jwt-expired")

    assert adapter.get_course(COURSE_ID) is not None
    assert fake_lms.token_requests == [TOKEN_TYPE_JWT]
    assert fake_lms.calls == [
        ("GET", "GET /api/courses/v1/courses/{course_key}", "JWT jwt-expired"),
        ("GET", "GET /api/courses/v1/courses/{course_key}", f"JWT {JWT_ISSUED}"),
    ]

    # Teams still uses the untouched opaque token, with no new token request.
    assert list(adapter.iter_groups(COURSE_ID))
    assert fake_lms.token_requests == [TOKEN_TYPE_JWT]
    assert cache.get(adapter.client._token_cache_key(TOKEN_TYPE_BEARER)) == "opaque-live"
    assert ("GET", "GET /api/team/v0/teams/", "Bearer opaque-live") in fake_lms.calls


def test_bearer_401_refreshes_only_the_opaque_token(
    adapter: OpenEdxConnectorAdapter, fake_lms: FakeOpenEdxLms
) -> None:
    """A rejected Teams token is replaced on its own, and the cached JWT is left alone."""
    cache.set(adapter.client._token_cache_key(TOKEN_TYPE_JWT), "jwt-live", timeout=3600)
    cache.set(adapter.client._token_cache_key(TOKEN_TYPE_BEARER), "opaque-expired", timeout=3600)
    fake_lms.reject_once.add("Bearer opaque-expired")

    assert list(adapter.iter_groups(COURSE_ID))
    assert fake_lms.token_requests == [TOKEN_TYPE_BEARER]
    assert ("GET", "GET /api/team/v0/teams/", f"Bearer {OPAQUE_ISSUED}") in fake_lms.calls
    assert cache.get(adapter.client._token_cache_key(TOKEN_TYPE_JWT)) == "jwt-live"
    assert cache.get(adapter.client._token_cache_key(TOKEN_TYPE_BEARER)) == OPAQUE_ISSUED


def test_get_token_requests_the_type_it_is_asked_for(
    adapter: OpenEdxConnectorAdapter, mock_session: MagicMock
) -> None:
    """A JWT request carries token_type=jwt, and a bearer request does not."""
    mock_session.request.side_effect = [
        make_mock_response(
            200, json_data={"access_token": JWT_ISSUED, "token_type": "JWT", "expires_in": 60}
        ),
        make_mock_response(200, json_data={"access_token": OPAQUE_ISSUED, "expires_in": 60}),
    ]
    assert adapter.get_token(TOKEN_TYPE_JWT) == (JWT_ISSUED, 60)
    assert mock_session.request.call_args.kwargs["data"] == {
        "grant_type": "client_credentials",
        "token_type": "jwt",
    }
    assert adapter.get_token(TOKEN_TYPE_BEARER) == (OPAQUE_ISSUED, 60)
    assert mock_session.request.call_args.kwargs["data"] == {"grant_type": "client_credentials"}


def test_jwt_request_refuses_an_opaque_token(
    adapter: OpenEdxConnectorAdapter, mock_session: MagicMock
) -> None:
    """If the LMS ignores token_type=jwt, the token is refused instead of sent as "JWT <opaque>"."""
    mock_session.request.return_value = make_mock_response(
        200, json_data={"access_token": "opaque", "token_type": "Bearer", "expires_in": 60}
    )
    with pytest.raises(ConnectorHttpError) as exc_info:
        adapter.get_token(TOKEN_TYPE_JWT)
    assert exc_info.value.error_code == "auth_failed"
    assert "Bearer token for a jwt request" in exc_info.value.message


def test_check_acquires_both_token_types(
    adapter: OpenEdxConnectorAdapter, fake_lms: FakeOpenEdxLms
) -> None:
    """check() proves both token types can be issued, since a sync needs both."""
    assert adapter.check() == []
    assert fake_lms.token_requests == [TOKEN_TYPE_BEARER, TOKEN_TYPE_JWT]


def test_check_reports_a_refused_jwt_token(
    adapter: OpenEdxConnectorAdapter, mock_session: MagicMock
) -> None:
    """A JWT that cannot be issued is named in the finding, even when the opaque token works."""
    cache.clear()
    mock_session.request.side_effect = [
        make_mock_response(200, json_data={"access_token": "opaque", "expires_in": 60}),
        make_mock_response(401),
    ]
    findings = adapter.check()
    assert len(findings) == 1
    assert findings[0].startswith("OAuth2 authentication failed (jwt):")
