"""Tests for the fake Open edX REST surface, its roster command, and the demo sync through it.

The adapter-level and sync tests run the real OpenEdxConnectorAdapter and the real sync_course
against the fake. A requests.Session is mounted with a transport that forwards each request to
Django's test client, so no socket is opened.
"""

from __future__ import annotations

import base64
import io
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import requests
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client
from django.urls import include, path
from django.utils import timezone
from requests.adapters import BaseAdapter
from requests.structures import CaseInsensitiveDict

from engage.accounts.management.commands.engage_seed_demo import (
    DEMO_COURSE_KEY,
    DEMO_DEEP_LINK_SESSION_ID,
    DEMO_LMS_URL,
    DEMO_PEERS,
    FAKE_ADMIN_PASSWORD,
    FAKE_OPENEDX_PATH,
)
from engage.accounts.models import User
from engage.connectors.adapters.openedx import OPENEDX_ALLOWLIST, OpenEdxConnectorAdapter
from engage.connectors.http import ConnectorHttpClient
from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
)
from engage.connectors.services import note_launch, set_course_tracked, track_course
from engage.events.models import Event
from engage.events.services import create_event, publish_event, visible_events_for
from engage.fake_lms.management.commands.engage_fake_roster import Command as RosterCommand
from engage.fake_lms.openedx import (
    ACCESS_TOKEN,
    ACCOUNT_IDS,
    CONNECTOR_CLIENT_ID,
    CONNECTOR_CLIENT_SECRET,
    COURSE_ID,
    JWT_ACCESS_TOKEN,
    remove_member,
    removed_usernames,
    reset_roster,
    restore_member,
)
from engage.fake_lms.signing import PERSONAS
from engage.identity.models import ProviderAccount
from engage.lti.models import DeepLinkSession, LTIContext
from engage.organizations.models import Membership, Organization
from engage.organizations.services import organization_is_visible_to

urlpatterns = [
    path("fake_lms/", include("engage.fake_lms.urls", namespace="fake_lms")),
]

FAKE_BASE = "http://localhost:5173"
FAKE_CONNECTOR_URL = f"{FAKE_BASE}{FAKE_OPENEDX_PATH}"
BACKEND = "http://testserver"
API = "/fake_lms/openedx"
ENCODED_COURSE = "course-v1%3AEngage%2BROBO101%2B2026_T1"
TOKEN_PATH = f"{API}/oauth2/access_token"
CATALOGUE_PATH = f"{API}/api/courses/v1/courses/?page_size=100"
COURSE_PATH = f"{API}/api/courses/v1/courses/{ENCODED_COURSE}"
ENROLLMENTS_PATH = f"{API}/api/enrollment/v1/enrollments?course_id={ENCODED_COURSE}&page_size=100"
ROLE_MEMBERS_PATH = f"{API}/courses/{ENCODED_COURSE}/instructor/api/list_course_role_members"
COHORTS_PATH = f"{API}/api/cohorts/v1/courses/{ENCODED_COURSE}/cohorts/?page_size=100&page=1"
COHORT_USERS_PATH = (
    f"{API}/api/cohorts/v1/courses/{ENCODED_COURSE}/cohorts/1/users/?page_size=100&page=1"
)
TEAMS_PATH = f"{API}/api/team/v0/teams/?course_id={ENCODED_COURSE}&page_size=100"
TEAM_MEMBERSHIP_PATH = f"{API}/api/team/v0/team_membership/?team_id=1&page_size=100"
ACCOUNTS_PATH = f"{API}/api/user/v1/accounts?username=learner,peer-1"
BEARER = f"Bearer {ACCESS_TOKEN}"
JWT_HEADER = f"JWT {JWT_ACCESS_TOKEN}"
PEER_USERNAMES = ("peer-1", "peer-2", "peer-3", "peer-4")


def _basic(client_id: str, secret: str) -> str:
    """Build an HTTP Basic Authorization header value.

    Args:
        client_id: The client id to encode.
        secret: The secret to encode.

    Returns:
        The header value, for example ``Basic ...``.
    """
    encoded = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
    return f"Basic {encoded}"


CONNECTOR_BASIC = _basic(CONNECTOR_CLIENT_ID, CONNECTOR_CLIENT_SECRET)


class _DjangoClientAdapter(BaseAdapter):
    """Transport that answers requests.Session traffic from a Django test client, in process."""

    def __init__(self, client: Client) -> None:
        """Bind the transport to one test client.

        Args:
            client: The Django test client that serves the requests.
        """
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
        """Forward one prepared request to the test client and wrap the answer.

        Args:
            request: The prepared request that requests built, with auth and body encoded.
            stream: Ignored; the body is buffered.
            timeout: Ignored.
            verify: Ignored.
            cert: Ignored.
            proxies: Ignored.

        Returns:
            A requests.Response carrying the status, headers and body of the Django response.
        """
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
        """Release nothing, because the transport holds no connection."""


def _bridge_session(client: Client) -> requests.Session:
    """Build a requests.Session whose traffic to the testserver origin goes to the test client.

    Args:
        client: The Django test client that serves the fake.

    Returns:
        The session, with environment proxies disabled.
    """
    session = requests.Session()
    session.trust_env = False
    session.mount("http://testserver/", _DjangoClientAdapter(client))
    return session


def _bridge_adapter(connector: Connector, client: Client) -> OpenEdxConnectorAdapter:
    """Build the real Open edX adapter, with its HTTP client routed through the bridge.

    The client's token fetcher is wired to the adapter, as the adapter's own default does.

    Args:
        connector: The demo connector whose base URLs the adapter uses.
        client: The Django test client that serves the fake.

    Returns:
        The adapter.
    """
    http = ConnectorHttpClient(connector, OPENEDX_ALLOWLIST, session=_bridge_session(client))
    adapter = OpenEdxConnectorAdapter(connector, client=http)
    http.token_fetcher = adapter.get_token
    return adapter


@pytest.fixture(autouse=True)
def roster_dir(tmp_path: Path, settings: Any) -> Path:
    """Keep the roster file in a temporary BASE_DIR, and route the URLs to the fake.

    Args:
        tmp_path: Pytest's temporary directory for this test.
        settings: Pytest-django's settings fixture.

    Returns:
        The temporary base directory.
    """
    settings.BASE_DIR = tmp_path
    settings.ROOT_URLCONF = __name__
    return tmp_path


@pytest.fixture
def fake_mode(settings: Any) -> None:
    """Turn on the seed's fake-LMS mode and debug mode, which the seed requires.

    Args:
        settings: Pytest-django's settings fixture.
    """
    settings.DEBUG = True
    settings.ENABLE_FAKE_LMS = True


def _seed_fake(**options: Any) -> None:
    """Seed the demo in fake mode with the given options, flushing first.

    Args:
        **options: Extra options for engage_seed_demo, such as base_url or untracked_course.
    """
    call_command("engage_seed_demo", flush=True, **options)


def _fake_connector(base_url: str = FAKE_CONNECTOR_URL) -> Connector:
    """Return the seeded fake-mode connector.

    Args:
        base_url: The connector's public base URL.

    Returns:
        The connector row.
    """
    return Connector.objects.get(kind=Connector.Kind.OPENEDX, base_url=base_url)


def _call(client: Client, method: str, target: str, body: Any = None, **headers: str) -> Any:
    """Send one request to the fake, as a JSON body when a body is given.

    Args:
        client: The Django test client.
        method: HTTP method.
        target: Path with an optional query string.
        body: JSON-serialisable body, or None for no body.
        **headers: Extra WSGI headers, such as HTTP_AUTHORIZATION.

    Returns:
        The Django response.
    """
    if body is None:
        return client.generic(method, target, **headers)
    return client.generic(
        method, target, data=json.dumps(body), content_type="application/json", **headers
    )


def test_token_endpoint_issues_the_bearer_token_for_the_connector_credentials() -> None:
    """Good Basic credentials and the client_credentials grant get the fixture bearer token."""
    response = Client().post(
        TOKEN_PATH, {"grant_type": "client_credentials"}, HTTP_AUTHORIZATION=CONNECTOR_BASIC
    )
    assert response.status_code == 200
    assert response.json() == {
        "access_token": ACCESS_TOKEN,
        "token_type": "Bearer",
        "expires_in": 3600,
    }


def test_token_endpoint_issues_a_jwt_when_the_connector_asks_for_one() -> None:
    """token_type=jwt gets the JWT fixture, and the opaque token is not issued in its place."""
    response = Client().post(
        TOKEN_PATH,
        {"grant_type": "client_credentials", "token_type": "jwt"},
        HTTP_AUTHORIZATION=CONNECTOR_BASIC,
    )
    assert response.status_code == 200
    assert response.json() == {
        "access_token": JWT_ACCESS_TOKEN,
        "token_type": "JWT",
        "expires_in": 3600,
    }


@pytest.mark.parametrize(
    ("authorization", "grant", "label"),
    [
        pytest.param(_basic(CONNECTOR_CLIENT_ID, "wrong"), "client_credentials", "bad secret"),
        pytest.param(_basic("someone-else", CONNECTOR_CLIENT_SECRET), "client_credentials", "id"),
        pytest.param(None, "client_credentials", "no credentials"),
        pytest.param("Basic !!!not-base64", "client_credentials", "malformed base64"),
        pytest.param(
            "Basic " + base64.b64encode(b"no-separator").decode(),
            "client_credentials",
            "no colon",
        ),
        pytest.param(
            "Basic " + base64.b64encode("engage-demo-connector:sécret".encode()).decode(),
            "client_credentials",
            "non-ASCII secret",
        ),
        pytest.param(CONNECTOR_BASIC, "password", "wrong grant"),
    ],
)
def test_token_endpoint_refuses_bad_credentials_grant_and_malformed_headers(
    authorization: str | None, grant: str, label: str
) -> None:
    """Every credential or grant that is not the connector's pair gets 401 JSON, never a token.

    Args:
        authorization: Authorization header value, or None to omit it.
        grant: grant_type form field.
        label: Name of the case, shown in the test id.
    """
    headers = {} if authorization is None else {"HTTP_AUTHORIZATION": authorization}
    response = Client().post(TOKEN_PATH, {"grant_type": grant}, **headers)
    assert response.status_code == 401, label
    assert "access_token" not in response.json()
    assert "detail" in response.json()


API_CALLS = [
    pytest.param("GET", CATALOGUE_PATH, None, id="catalogue"),
    pytest.param("GET", COURSE_PATH, None, id="course"),
    pytest.param("GET", ENROLLMENTS_PATH, None, id="enrollments"),
    pytest.param("POST", ROLE_MEMBERS_PATH, {"rolename": "instructor"}, id="role-members"),
    pytest.param("GET", COHORTS_PATH, None, id="cohorts"),
    pytest.param("GET", COHORT_USERS_PATH, None, id="cohort-users"),
    pytest.param("GET", TEAMS_PATH, None, id="teams"),
    pytest.param("GET", TEAM_MEMBERSHIP_PATH, None, id="team-membership"),
    pytest.param("GET", ACCOUNTS_PATH, None, id="accounts"),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("method", "target", "body"), API_CALLS)
@pytest.mark.parametrize(
    "authorization",
    [None, "Bearer wrong-token", CONNECTOR_BASIC],
    ids=["missing", "wrong-bearer", "basic-scheme"],
)
def test_every_api_endpoint_refuses_a_missing_or_wrong_bearer_token(
    method: str, target: str, body: Any, authorization: str | None
) -> None:
    """Each API endpoint answers 401 JSON without the fixture bearer token.

    Args:
        method: HTTP method of the endpoint.
        target: Path of the endpoint.
        body: JSON body, or None.
        authorization: Authorization header value that must be refused.
    """
    headers = {} if authorization is None else {"HTTP_AUTHORIZATION": authorization}
    response = _call(Client(), method, target, body, **headers)
    assert response.status_code == 401
    assert "detail" in response.json()


# The Verawood matrix: which Authorization scheme each endpoint takes. The roster needs the JWT,
# Teams needs the opaque token, and the rest take either.
SCHEME_MATRIX = [
    pytest.param("GET", CATALOGUE_PATH, None, {BEARER, JWT_HEADER}, id="catalogue"),
    pytest.param("GET", COURSE_PATH, None, {BEARER, JWT_HEADER}, id="course"),
    pytest.param("GET", ENROLLMENTS_PATH, None, {BEARER, JWT_HEADER}, id="enrollments"),
    pytest.param("GET", COHORTS_PATH, None, {BEARER, JWT_HEADER}, id="cohorts"),
    pytest.param("GET", COHORT_USERS_PATH, None, {BEARER, JWT_HEADER}, id="cohort-users"),
    pytest.param("GET", ACCOUNTS_PATH, None, {BEARER, JWT_HEADER}, id="accounts"),
    pytest.param(
        "POST", ROLE_MEMBERS_PATH, {"rolename": "instructor"}, {JWT_HEADER}, id="role-members"
    ),
    pytest.param("GET", TEAMS_PATH, None, {BEARER}, id="teams"),
    pytest.param("GET", TEAM_MEMBERSHIP_PATH, None, {BEARER}, id="team-membership"),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("method", "target", "body", "accepted"), SCHEME_MATRIX)
def test_each_endpoint_takes_exactly_the_scheme_the_lms_takes(
    method: str, target: str, body: Any, accepted: set[str]
) -> None:
    """Each endpoint answers 200 to the schemes the real LMS accepts, and 401 to the others.

    Args:
        method: HTTP method of the endpoint.
        target: Path of the endpoint.
        body: JSON body, or None.
        accepted: Authorization headers that the endpoint must accept.
    """
    for header in (BEARER, JWT_HEADER):
        status = _call(Client(), method, target, body, HTTP_AUTHORIZATION=header).status_code
        expected = 200 if header in accepted else 401
        assert status == expected, f"{method} {target} with {header.split(' ')[0]}"


@pytest.mark.parametrize(
    "target",
    [
        f"{API}/api/courses/v1/courses/course-v1:Engage+ROBO101+2026_T1",
        f"{API}/api/courses/v1/courses/{ENCODED_COURSE}",
    ],
    ids=["decoded", "percent-encoded"],
)
def test_course_id_resolves_whether_or_not_it_arrives_percent_encoded(target: str) -> None:
    """Django decodes the path, so the encoded and plain course keys both name the course.

    Args:
        target: Course detail path, with the course key encoded or decoded.
    """
    response = _call(Client(), "GET", target, HTTP_AUTHORIZATION=BEARER)
    assert response.status_code == 200
    assert response.json()["id"] == COURSE_ID


@pytest.mark.django_db
def test_course_metadata_and_catalogue_match_the_adapter_shape() -> None:
    """The course record has the fields the adapter parses, with a date range that is current."""
    client = Client()
    course = _call(client, "GET", COURSE_PATH, HTTP_AUTHORIZATION=BEARER).json()
    assert set(course) == {"id", "name", "number", "start", "end"}
    assert (course["id"], course["name"], course["number"]) == (
        COURSE_ID,
        "Intro to Robotics",
        "ROBO101",
    )
    start = datetime.fromisoformat(course["start"])
    end = datetime.fromisoformat(course["end"])
    assert start < datetime.now(start.tzinfo) < end

    catalogue = _call(client, "GET", CATALOGUE_PATH, HTTP_AUTHORIZATION=BEARER).json()
    assert [row["id"] for row in catalogue["results"]] == [COURSE_ID]
    assert catalogue["pagination"]["next"] is None
    assert catalogue["next"] is None


@pytest.mark.django_db
def test_unknown_course_is_404_and_a_missing_course_id_is_400() -> None:
    """An unknown course is 404 on every course-scoped endpoint, and enrolments need course_id."""
    client = Client()
    unknown = f"{API}/api/courses/v1/courses/course-v1%3AOther%2BCS1%2B2026_T1"
    assert _call(client, "GET", unknown, HTTP_AUTHORIZATION=BEARER).status_code == 404
    assert (
        _call(
            client,
            "GET",
            f"{API}/api/enrollment/v1/enrollments",
            HTTP_AUTHORIZATION=BEARER,
        ).status_code
        == 400
    )


@pytest.mark.django_db
def test_enrollments_list_the_active_roster_in_the_adapter_shape() -> None:
    """Each enrolment row names the username and is active, and the page has no next link."""
    body = _call(Client(), "GET", ENROLLMENTS_PATH, HTTP_AUTHORIZATION=BEARER).json()
    assert body["next"] is None
    assert {row["user"] for row in body["results"]} == {
        "learner",
        "instructor",
        *PEER_USERNAMES,
    }
    assert all(row["is_active"] is True for row in body["results"])
    assert all(row["course_details"] == {"course_id": COURSE_ID} for row in body["results"])


@pytest.mark.django_db
def test_role_members_use_the_lms_shape_for_both_roles() -> None:
    """Members sit under the role name, as the LMS returns them, and the staff role has an officer.

    The adapter reads the staff role first and the instructor role second. The staff role holds
    the officer, who is not enrolled, so the sync adds them from the roster alone.
    """
    client = Client()
    instructor = _call(
        client,
        "POST",
        ROLE_MEMBERS_PATH,
        {"rolename": "instructor", "page": 1, "page_size": 100},
        HTTP_AUTHORIZATION=JWT_HEADER,
    ).json()
    assert instructor == {
        "course_id": COURSE_ID,
        "instructor": [
            {
                "username": "instructor",
                "email": "instructor@campus.edu",
                "first_name": "Riley",
                "last_name": "Instructor",
            }
        ],
        "count": 1,
        "num_pages": 1,
        "current_page": 1,
    }

    staff = _call(
        client, "POST", ROLE_MEMBERS_PATH, {"rolename": "staff"}, HTTP_AUTHORIZATION=JWT_HEADER
    ).json()
    assert staff["staff"] == [
        {
            "username": "officer",
            "email": "officer@campus.edu",
            "first_name": "Alex",
            "last_name": "Officer",
        }
    ]
    assert "users" not in staff
    assert (staff["count"], staff["num_pages"], staff["current_page"]) == (1, 1, 1)


@pytest.mark.django_db
def test_role_members_paginate_and_reject_out_of_range_paging() -> None:
    """A page past the end is empty, page_size is capped at 100, and bad paging is a 400."""
    client = Client()
    past_end = _call(
        client,
        "POST",
        ROLE_MEMBERS_PATH,
        {"rolename": "staff", "page": 2, "page_size": 1},
        HTTP_AUTHORIZATION=JWT_HEADER,
    ).json()
    assert past_end["staff"] == []
    assert (past_end["count"], past_end["num_pages"], past_end["current_page"]) == (1, 1, 2)

    for bad_paging in ({"page": 0}, {"page_size": 101}, {"page": True}, {"page_size": "10"}):
        response = _call(
            client,
            "POST",
            ROLE_MEMBERS_PATH,
            {"rolename": "staff", **bad_paging},
            HTTP_AUTHORIZATION=JWT_HEADER,
        )
        assert response.status_code == 400, bad_paging

    unknown_role = _call(
        client, "POST", ROLE_MEMBERS_PATH, {"rolename": "root"}, HTTP_AUTHORIZATION=JWT_HEADER
    )
    assert unknown_role.status_code == 400
    not_json = client.generic(
        "POST",
        ROLE_MEMBERS_PATH,
        data="rolename=instructor",
        content_type="text/plain",
        HTTP_AUTHORIZATION=JWT_HEADER,
    )
    assert not_json.status_code == 400


@pytest.mark.django_db
def test_cohorts_teams_and_accounts_match_the_adapter_shapes() -> None:
    """The cohort list and members, empty teams, and integer account ids have the adapter shape."""
    client = Client()
    cohorts = _call(client, "GET", COHORTS_PATH, HTTP_AUTHORIZATION=BEARER).json()
    assert cohorts == {"results": [{"id": 1, "name": "Cohort A"}], "num_pages": 1, "next": None}

    members = _call(client, "GET", COHORT_USERS_PATH, HTTP_AUTHORIZATION=BEARER).json()
    assert [row["username"] for row in members["results"]] == ["learner", *PEER_USERNAMES]
    assert members["num_pages"] == 1 and members["next"] is None

    unknown_cohort = f"{API}/api/cohorts/v1/courses/{ENCODED_COURSE}/cohorts/2/users/"
    assert _call(client, "GET", unknown_cohort, HTTP_AUTHORIZATION=BEARER).status_code == 404

    assert _call(client, "GET", TEAMS_PATH, HTTP_AUTHORIZATION=BEARER).json() == {
        "results": [],
        "next": None,
    }
    assert _call(client, "GET", TEAM_MEMBERSHIP_PATH, HTTP_AUTHORIZATION=BEARER).json() == {
        "results": [],
        "next": None,
    }

    accounts = _call(
        client,
        "GET",
        f"{API}/api/user/v1/accounts?username=learner,nobody,peer-1",
        HTTP_AUTHORIZATION=BEARER,
    ).json()
    assert accounts == [{"id": 1, "username": "learner"}, {"id": 11, "username": "peer-1"}]
    assert all(isinstance(row["id"], int) for row in accounts)


@pytest.mark.django_db
def test_removed_member_leaves_roster_roles_and_cohort_but_still_resolves(
    roster_dir: Path,
) -> None:
    """A removed member disappears from the roster endpoints, but the account still resolves.

    Restoring and resetting both bring the member back.

    Args:
        roster_dir: The temporary base directory that holds the roster file.
    """
    client = Client()
    remove_member("learner")
    remove_member("instructor")

    roster = _call(client, "GET", ENROLLMENTS_PATH, HTTP_AUTHORIZATION=BEARER).json()
    assert {row["user"] for row in roster["results"]} == set(PEER_USERNAMES)
    instructors = _call(
        client, "POST", ROLE_MEMBERS_PATH, {"rolename": "instructor"}, HTTP_AUTHORIZATION=JWT_HEADER
    ).json()
    assert instructors["instructor"] == []
    cohort = _call(client, "GET", COHORT_USERS_PATH, HTTP_AUTHORIZATION=BEARER).json()
    assert [row["username"] for row in cohort["results"]] == list(PEER_USERNAMES)
    accounts = _call(
        client, "GET", f"{API}/api/user/v1/accounts?username=learner", HTTP_AUTHORIZATION=BEARER
    ).json()
    assert accounts == [{"id": 1, "username": "learner"}]

    restore_member("learner")
    assert removed_usernames() == {"instructor"}
    roster = _call(client, "GET", ENROLLMENTS_PATH, HTTP_AUTHORIZATION=BEARER).json()
    assert "learner" in {row["user"] for row in roster["results"]}

    reset_roster()
    assert not removed_usernames()
    assert not (roster_dir / "fake_lms" / "openedx_roster.json").exists()
    reset_roster()  # a second reset is not an error
    instructors = _call(
        client, "POST", ROLE_MEMBERS_PATH, {"rolename": "instructor"}, HTTP_AUTHORIZATION=JWT_HEADER
    ).json()
    assert [row["username"] for row in instructors["instructor"]] == ["instructor"]


def test_roster_file_holds_the_removed_list_and_refuses_unknown_usernames(
    roster_dir: Path,
) -> None:
    """The file is the documented shape, is replaced without temporary leftovers, and is strict.

    Args:
        roster_dir: The temporary base directory that holds the roster file.
    """
    remove_member("peer-2")
    remove_member("learner")
    roster_file = roster_dir / "fake_lms" / "openedx_roster.json"
    assert json.loads(roster_file.read_text()) == {"removed": ["learner", "peer-2"]}
    assert sorted(p.name for p in roster_file.parent.iterdir()) == ["openedx_roster.json"]

    with pytest.raises(ValueError, match="Unknown fake Open edX username"):
        remove_member("nobody")
    with pytest.raises(ValueError, match="Unknown fake Open edX username"):
        restore_member("nobody")

    roster_file.write_text('{"removed": "learner"}')
    with pytest.raises(ValueError, match="'removed' list"):
        removed_usernames()


def test_management_command_removes_restores_and_resets(roster_dir: Path) -> None:
    """The roster command applies each action, prints the removed members, and refuses misuse.

    Args:
        roster_dir: The temporary base directory that holds the roster file.
    """
    out = io.StringIO()
    call_command(RosterCommand(), remove="learner", stdout=out)
    assert "Removed learner" in out.getvalue()
    assert removed_usernames() == {"learner"}

    out = io.StringIO()
    call_command(RosterCommand(), restore="learner", stdout=out)
    assert "Restored learner" in out.getvalue()
    assert removed_usernames() == set()

    remove_member("peer-1")
    call_command(RosterCommand(), reset=True, stdout=io.StringIO())
    assert removed_usernames() == set()

    with pytest.raises(CommandError):
        call_command(RosterCommand(), remove="learner", reset=True)
    with pytest.raises(CommandError):
        call_command(RosterCommand())
    with pytest.raises(CommandError, match="Unknown fake Open edX username"):
        call_command(RosterCommand(), remove="nobody")


def test_fixture_ids_agree_with_the_seeded_accounts_and_the_persona() -> None:
    """The fake's account ids are the ids the demo seed stores for the same usernames."""
    assert ACCOUNT_IDS["learner"] == int(PERSONAS["learner"].lms_user_id) == 1
    assert ACCOUNT_IDS["instructor"] == int(PERSONAS["instructor"].lms_user_id) == 4
    for _name, _email, lms_id, username in DEMO_PEERS:
        assert ACCOUNT_IDS[username] == int(lms_id)


@pytest.mark.django_db
def test_fake_mode_seed_points_the_connector_at_the_fake_open_edx(
    fake_mode: None, roster_dir: Path
) -> None:
    """Fake mode points the connector at the fake REST origins and sets the admin password.

    The seed also resets the roster, so a fresh run does not inherit earlier removals.

    Args:
        fake_mode: Turns on fake-LMS mode.
        roster_dir: The temporary base directory that holds the roster file.
    """
    remove_member("learner")
    _seed_fake()

    connector = _fake_connector()
    assert connector.kind == Connector.Kind.OPENEDX
    assert connector.internal_base_url == "http://127.0.0.1:8000/fake_lms/openedx"
    assert connector.client_id == CONNECTOR_CLIENT_ID
    assert connector.client_secret_env == "ENGAGE_DEMO_CONNECTOR_SECRET"
    assert connector.enabled is True
    assert not Connector.objects.filter(base_url=DEMO_LMS_URL).exists()

    admin = User.objects.get(email="admin@campus.edu")
    assert admin.check_password(FAKE_ADMIN_PASSWORD)
    assert not removed_usernames()


@pytest.mark.django_db
def test_untracked_seed_discovers_the_course_without_its_roster_or_spaces(
    fake_mode: None,
) -> None:
    """The untracked seed leaves the course discovered and writes none of its roster or spaces.

    The accounts, the LTI context, the picker session and the club memberships are still seeded.
    A learner launch does not track the course, which is what keeps it untracked.

    Args:
        fake_mode: Turns on fake-LMS mode.
    """
    _seed_fake(untracked_course=True)

    connector = _fake_connector()
    course = Course.objects.get(connector=connector, external_id=DEMO_COURSE_KEY)
    assert course.tracked is False
    assert course.synced_at is None
    assert course.status == Course.Status.ACTIVE
    assert course.missing_since is None
    assert (course.title, course.short_code) == ("Intro to Robotics", "ROBO101")
    assert course.space is None
    assert not CourseGroup.objects.filter(course=course).exists()
    assert not Enrollment.objects.filter(course=course).exists()
    assert not CourseGroupMembership.objects.filter(group__course=course).exists()
    assert not ExternalUser.objects.filter(connector=connector).exists()
    assert not Organization.objects.filter(kind=Organization.Kind.COURSE_SPACE).exists()
    assert not Event.objects.filter(title="Robotics Lab 1: Sensors and State").exists()

    assert connector.auto_track_launched_courses is False
    lti_context = LTIContext.objects.get(context_id=DEMO_COURSE_KEY)
    note_launch(lti_context)
    course.refresh_from_db()
    assert course.tracked is False

    assert ProviderAccount.objects.filter(username="instructor").exists()
    assert DeepLinkSession.objects.filter(id=DEMO_DEEP_LINK_SESSION_ID).exists()
    robotics = Organization.objects.get(slug="robotics-society")
    assert Membership.objects.filter(
        organization=robotics, user__email__in=[email for _, email, _, _ in DEMO_PEERS]
    ).count() == len(DEMO_PEERS)


@pytest.mark.django_db
def test_flush_removes_the_fake_mode_connector(fake_mode: None, settings: Any) -> None:
    """A flush in the other mode removes the fake-mode connector and keeps the demo one.

    Args:
        fake_mode: Turns on fake-LMS mode.
        settings: Pytest-django's settings fixture.
    """
    _seed_fake()
    assert Connector.objects.filter(base_url=FAKE_CONNECTOR_URL).exists()

    settings.ENABLE_FAKE_LMS = False
    call_command("engage_seed_demo", flush=True)

    assert not Connector.objects.filter(base_url=FAKE_CONNECTOR_URL).exists()
    assert Connector.objects.filter(base_url=DEMO_LMS_URL).count() == 1


@pytest.fixture
def bridge_env(monkeypatch: pytest.MonkeyPatch) -> Client:
    """Provide the connector secret that the adapter reads, and a client for the fake.

    Args:
        monkeypatch: Pytest's monkeypatch fixture, which restores the environment.

    Returns:
        A Django test client that serves the fake.
    """
    monkeypatch.setenv("ENGAGE_DEMO_CONNECTOR_SECRET", CONNECTOR_CLIENT_SECRET)
    return Client()


@pytest.mark.django_db
def test_openedx_adapter_reads_the_fake_roster_through_the_bridge(
    fake_mode: None, bridge_env: Client
) -> None:
    """The real adapter reads the course, roles, cohort and accounts from the fake, unchanged.

    Args:
        fake_mode: Turns on fake-LMS mode.
        bridge_env: Connector secret and the test client for the fake.
    """
    _seed_fake(base_url=BACKEND, backend_url=BACKEND, untracked_course=True)
    connector = Connector.objects.get(base_url=f"{BACKEND}{FAKE_OPENEDX_PATH}")
    adapter = _bridge_adapter(connector, bridge_env)

    remote = adapter.get_course(COURSE_ID)
    assert remote is not None
    assert (remote.external_id, remote.title, remote.short_code) == (
        COURSE_ID,
        "Intro to Robotics",
        "ROBO101",
    )
    assert remote.starts_at is not None and remote.ends_at is not None

    roles = {e.member.username: (e.role, e.is_active) for e in adapter.iter_enrollments(COURSE_ID)}
    assert roles == {
        "learner": ("learner", True),
        "instructor": ("teaching_staff", True),
        # Staff who are not enrolled are added from the staff roster.
        "officer": ("teaching_staff", True),
        **{name: ("learner", True) for name in PEER_USERNAMES},
    }

    groups = list(adapter.iter_groups(COURSE_ID))
    assert [(g.kind, g.external_id, g.name) for g in groups] == [("cohort", "1", "Cohort A")]
    assert {m.username for m in groups[0].members} == {"learner", *PEER_USERNAMES}

    assert adapter.resolve_user_ids(["learner", "peer-1", "nobody"]) == {
        "learner": "1",
        "peer-1": "11",
    }


@pytest.mark.django_db
def test_engage_sync_mirrors_the_fake_course_and_drops_then_restores_a_removed_learner(
    fake_mode: None, bridge_env: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real sync builds the course from the fake, and a removal leaves the learner out.

    The removal takes effect only after a job is queued and drained, because the connector's
    sync interval is 3650 days. The learner's visibility of the course space and of a published
    member event follows the removal, and restoring the learner brings both back.

    Args:
        fake_mode: Turns on fake-LMS mode.
        bridge_env: Connector secret and the test client for the fake.
        monkeypatch: Pytest's monkeypatch fixture, used to route the sync through the bridge.
    """
    _seed_fake(base_url=BACKEND, backend_url=BACKEND, untracked_course=True)
    connector = Connector.objects.get(base_url=f"{BACKEND}{FAKE_OPENEDX_PATH}")
    monkeypatch.setattr(
        "engage.connectors.services.get_adapter",
        lambda conn: _bridge_adapter(conn, bridge_env),
    )
    admin = User.objects.get(email="admin@campus.edu")
    learner = User.objects.get(email="learner@campus.edu")
    instructor = User.objects.get(email="instructor@campus.edu")
    course = Course.objects.get(connector=connector, external_id=COURSE_ID)

    def drain() -> None:
        """Run engage_sync --once, which drains every queued sync job through the real sync."""
        call_command("engage_sync", "--once", stdout=io.StringIO())

    set_course_tracked(course, tracked=True, actor=admin)
    drain()
    course.refresh_from_db()
    assert course.tracked is True and course.synced_at is not None
    assert course.space is not None
    space = course.space
    cohort = CourseGroup.objects.get(course=course, kind=CourseGroup.Kind.COHORT)
    assert cohort.space is not None

    active = Enrollment.objects.filter(course=course, is_active=True)
    assert {e.external_user.username: e.role for e in active} == {
        "learner": Enrollment.Role.LEARNER,
        "instructor": Enrollment.Role.TEACHING_STAFF,
        "officer": Enrollment.Role.TEACHING_STAFF,
        **{name: Enrollment.Role.LEARNER for name in PEER_USERNAMES},
    }
    assert {
        m.enrollment.external_user.username
        for m in CourseGroupMembership.objects.filter(group=cohort)
    } == {"learner", *PEER_USERNAMES}
    assert ExternalUser.objects.get(connector=connector, external_user_id="1").user == learner
    assert Membership.objects.get(organization=space, user=instructor).role == (
        Membership.Role.OFFICER
    )
    # The officer is staff on the roster but not enrolled, so only the staff role makes them one.
    officer = User.objects.get(email="officer@campus.edu")
    assert Membership.objects.get(organization=space, user=officer).role == (
        Membership.Role.OFFICER
    )
    assert Membership.objects.get(organization=space, user=learner).state == (
        Membership.State.ACTIVE
    )
    assert organization_is_visible_to(learner, space)

    lab = create_event(
        instructor,
        space,
        title="Robotics Lab 1: Sensors and State",
        starts_at=timezone.now() + timedelta(days=3),
        ends_at=timezone.now() + timedelta(days=3, hours=2),
        category=Event.Category.WORKSHOP,
        location="Robotics Lab, Engineering Hall 2",
        description="Visibility probe for the removal test.",
    )
    publish_event(instructor, lab)
    assert visible_events_for(learner).filter(pk=lab.pk).exists()

    remove_member("learner")
    track_course(connector, COURSE_ID, actor=admin)
    drain()
    assert not Enrollment.objects.get(course=course, external_user__username="learner").is_active
    assert Membership.objects.get(organization=space, user=learner).state == (
        Membership.State.REMOVED
    )
    assert not CourseGroupMembership.objects.filter(
        group=cohort, enrollment__external_user__username="learner"
    ).exists()
    assert Membership.objects.get(organization=cohort.space, user=learner).state == (
        Membership.State.REMOVED
    )
    assert not organization_is_visible_to(learner, space)
    assert not visible_events_for(learner).filter(pk=lab.pk).exists()

    restore_member("learner")
    track_course(connector, COURSE_ID, actor=admin)
    drain()
    assert Enrollment.objects.get(course=course, external_user__username="learner").is_active
    assert Membership.objects.get(organization=space, user=learner).state == (
        Membership.State.ACTIVE
    )
    assert organization_is_visible_to(learner, space)
    assert visible_events_for(learner).filter(pk=lab.pk).exists()
