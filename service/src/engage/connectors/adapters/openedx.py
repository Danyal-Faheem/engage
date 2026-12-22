"""Open edX LMS connector adapter implementing the ConnectorAdapter protocol.

Platform Findings & Architecture Notes (Open edX Tutor 22 / Verawood):
---------------------------------------------------------------------
1. Authentication & Tokens:
   - DOT grant type `client_credentials` issued to an application owned by a staff
     user (`--staff`).
   - Two token types come from `POST /oauth2/access_token` with HTTP Basic Auth
     `(client_id, client_secret)`: an opaque token (no `token_type` parameter), sent as
     `Authorization: Bearer <token>`, and a JWT (`token_type=jwt`), sent as
     `Authorization: JWT <token>`. Open edX sets `JWT_AUTH_HEADER_PREFIX = 'JWT'`.
   - No single token type works everywhere. Measured on the Verawood LMS (HTTP status):
     enrollments, accounts, cohorts and courses return 200 with either type; the instructor
     `list_course_role_members` returns 401 with Bearer and 200 with JWT; the teams APIs
     return 200 with Bearer and 401 with JWT. The roster view inherits
     `DEFAULT_AUTHENTICATION_CLASSES` (JwtAuthentication and session), while the Teams views
     authenticate only with `BearerAuthenticationAllowInactiveUser`.
   - `token_type_for_path` picks the scheme per endpoint: Bearer for the Teams paths and JWT
     for everything else. JWT is the default because it is the Open edX DRF default, so a view
     that does not override authentication accepts it. Teams is the one view that opts out.
   - Each token type has its own cache entry and its own refresh. A 401 refreshes only the
     token type that was refused. Tokens live in the Django cache until they expire. The
     default production cache is a database table.

2. Courses API:
   - Metadata endpoint: `GET /api/courses/v1/courses/{course_key}`. Returns 404 if not found.
   - Catalogue endpoint: `GET /api/courses/v1/courses/?page_size=100`. Paginated via `next`
     link or cursor/page structure.

3. Enrollment API:
   - Course roster: `GET /api/enrollment/v1/enrollments?course_id={course_key}&page_size=100`.
     Cursor-based pagination (`next`), max 100 per page.
   - Permission: `IsAdminUser` (global staff).
   - Fields: `user` (username string), `is_active` (boolean), `created`, `course_details`.
     The `mode` field (audit, verified, honor) is explicitly discarded for data minimisation.

4. Staff Roster API:
   - Course staff & instructors:
     `POST /courses/{course_key}/instructor/api/list_course_role_members`
     with JSON payload `{"rolename": "instructor" | "staff", "page": N, "page_size": 100}`.
     Requires course instructor or global staff privileges.
   - Response (ListCourseRoleMembersView, lms/djangoapps/instructor/views/api.py): members sit
     under the role name, beside the paging keys:
     `{"course_id": ..., "<rolename>": [{"username", "email", "first_name", "last_name"}],
     "count": N, "num_pages": N, "current_page": N}`. `page_size` is capped at 100 and
     defaults to 20. A payload without the role key is `invalid_payload`, so a shape change
     fails the sync instead of demoting every officer. Paged on `num_pages`.
   - Response contains usernames, emails, and names. Emails and names are stripped
     immediately upon receipt to uphold privacy constraints.
   - Staff members are merged with learners; any user present in the staff roster is assigned
     the `teaching_staff` role.

5. Groups (Cohorts & Teams):
   - Cohorts: `GET /api/cohorts/v1/courses/{course_key}/cohorts/?page_size=100&page=N` returns a
     bare JSON array (not DRF paginated structure) with no `next` link. Paged until a short page.
     Members are fetched from
     `GET /api/cohorts/v1/courses/{course_key}/cohorts/{id}/users/?page_size=100`.
   - Teams: `GET /api/team/v0/teams/?course_id={course_key}&page_size=100`.
     Membership is fetched per team: `GET /api/team/v0/team_membership/?team_id={id}&page_size=100`.
     Note: Calling `team_membership/` with only `course_id` returns 400.

6. User Account ID Resolution:
   - User account resolution: `GET /api/user/v1/accounts?username=a,b,c` accepts a comma-separated
     list of usernames and returns account objects including numeric `id` and `username`.
   - Important: The parameter name MUST be singular `username=`. If plural `usernames=` is used,
     Open edX ignores it and returns the caller's own account. The adapter strictly verifies that
     returned records match the requested usernames in the batch.
   - All profile attributes (email, name, bio, etc.) are discarded immediately.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote_plus

from requests.auth import HTTPBasicAuth

from engage.connectors.adapters.base import (
    Capability,
    ConnectorAdapter,
    RemoteCourse,
    RemoteEnrollment,
    RemoteGroup,
    RemoteMember,
)
from engage.connectors.http import (
    NO_SECRET_HINT,
    TOKEN_TYPE_BEARER,
    TOKEN_TYPE_JWT,
    ConnectorHttpClient,
    ConnectorHttpError,
)
from engage.connectors.models import Connector, Course

if TYPE_CHECKING:
    from engage.lti.models import LTIContext

logger = logging.getLogger(__name__)

USERNAME_BATCH_SIZE = 50
# The guard refuses URLs over MAX_URL_LENGTH (2048). A name outside ASCII grows several times longer
# when it is encoded, so 50 of them do not always fit. The rest is room for the base URL.
USERNAME_QUERY_LENGTH = 1500

# The Teams views accept only opaque Bearer tokens (see the module docstring).
_TEAMS_PATH = re.compile(r"/api/team/v0/(?:teams|team_membership)/?")

# Each pattern is matched with fullmatch against the path only (no query string). Course keys
# are quote_plus-encoded, so a key cannot add a "/" segment. Topics and detail endpoints the
# adapter never calls are not listed.
OPENEDX_ALLOWLIST: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("POST", re.compile(r"/oauth2/access_token/?")),
    ("GET", re.compile(r"/api/courses/v1/courses/(?:[^/]+/?)?")),
    ("GET", re.compile(r"/api/enrollment/v1/enrollments/?")),
    ("POST", re.compile(r"/courses/[^/]+/instructor/api/list_course_role_members/?")),
    ("GET", re.compile(r"/api/cohorts/v1/courses/[^/]+/cohorts/(?:\d+/users/)?")),
    ("GET", _TEAMS_PATH),
    ("GET", re.compile(r"/api/user/v1/accounts/?")),
)


def token_type_for_path(path: str) -> str:
    """Return the access token type that an Open edX endpoint accepts.

    Args:
        path: Request path without query string.

    Returns:
        TOKEN_TYPE_BEARER for the Teams endpoints, otherwise TOKEN_TYPE_JWT.
    """
    return TOKEN_TYPE_BEARER if _TEAMS_PATH.fullmatch(path) else TOKEN_TYPE_JWT


def _username_batches(usernames: Sequence[str]) -> Iterator[list[str]]:
    """Split usernames into batches that fit in one accounts request.

    Args:
        usernames: Usernames to look up.

    Yields:
        Batches of at most USERNAME_BATCH_SIZE names whose encoded, comma-joined length is at most
        USERNAME_QUERY_LENGTH. A longer single name is a batch of its own.
    """
    batch: list[str] = []
    length = 0
    for username in usernames:
        size = len(quote_plus(username)) + 1
        if batch and (len(batch) == USERNAME_BATCH_SIZE or length + size > USERNAME_QUERY_LENGTH):
            yield batch
            batch, length = [], 0
        batch.append(username)
        length += size
    if batch:
        yield batch


def _parse_datetime(val: Any) -> datetime | None:
    """Parse ISO datetime string into datetime object. A value without an offset is UTC.

    Args:
        val: ISO formatted string or None.

    Returns:
        Parsed datetime object, or None if empty or invalid.
    """
    if not val:
        return None
    if isinstance(val, datetime):
        return val
    if isinstance(val, str):
        try:
            parsed = datetime.fromisoformat(val)
        except (ValueError, TypeError):
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


class OpenEdxConnectorAdapter(ConnectorAdapter):
    """LMS connector adapter for Open edX platforms (Tutor 22 / Verawood)."""

    def __init__(
        self,
        connector: Connector,
        client: ConnectorHttpClient | None = None,
    ) -> None:
        """Initialize OpenEdxConnectorAdapter.

        Args:
            connector: Target Connector instance.
            client: Optional pre-configured ConnectorHttpClient instance.
        """
        self.connector = connector
        if client is None:
            client = ConnectorHttpClient(connector=connector, allowlist=OPENEDX_ALLOWLIST)
        # The adapter owns its token policy, so an injected client gets the same wiring.
        client.token_fetcher = self.get_token
        client.token_type_for = token_type_for_path
        self.client = client

    def capabilities(self) -> frozenset[Capability]:
        """Return the capabilities supported by this adapter.

        Returns:
            Frozenset of Capability values.
        """
        return frozenset(
            {
                Capability.COURSE_CATALOGUE,
                Capability.ENROLLMENTS,
                Capability.COURSE_STAFF,
                Capability.GROUPS,
            }
        )

    def external_course_id_for(self, context: LTIContext) -> str | None:
        """Return the Open edX course key carried in the LTI context.

        Args:
            context: LTI context from a launch.

        Returns:
            ``context.context_id`` or ``None`` when blank.
        """
        return context.context_id or None

    def get_token(self, token_type: str = TOKEN_TYPE_BEARER) -> tuple[str, int]:
        """Fetch an OAuth2 access token of the requested type using client_credentials.

        Args:
            token_type: TOKEN_TYPE_BEARER for an opaque token, or TOKEN_TYPE_JWT for a JWT
                (requested with token_type=jwt).

        Returns:
            Tuple of (access_token, expires_in_seconds).

        Raises:
            ConnectorHttpError: If client credentials fail, the response is invalid, or the
                issued token is not of the requested type.
        """
        client_id = self.connector.client_id
        client_secret = self.connector.client_secret
        if not client_id or not client_secret:
            raise ConnectorHttpError(
                "auth_failed",
                message="Connector client_id or secret is not configured",
                hint=NO_SECRET_HINT,
            )

        form: dict[str, str] = {"grant_type": "client_credentials"}
        if token_type == TOKEN_TYPE_JWT:
            form["token_type"] = "jwt"
        elif token_type != TOKEN_TYPE_BEARER:
            raise ValueError(f"Unknown token type: {token_type!r}")

        resp = self.client.post(
            "/oauth2/access_token",
            data=form,
            auth=HTTPBasicAuth(client_id, client_secret),
            authenticate=False,
        )
        try:
            data = resp.json()
        except Exception as err:
            raise ConnectorHttpError(
                "invalid_payload",
                status_code=resp.status_code,
                message="Invalid token response payload",
            ) from err

        if not isinstance(data, dict):
            raise ConnectorHttpError(
                "invalid_payload",
                status_code=resp.status_code,
                message="Token response is not a JSON object",
            )

        access_token = data.get("access_token")
        if not access_token or not isinstance(access_token, str):
            raise ConnectorHttpError(
                "auth_failed",
                status_code=resp.status_code,
                message="Missing access_token in token response",
            )

        # Refuse a token of the wrong type rather than send it under the wrong scheme.
        issued_type = data.get("token_type")
        if isinstance(issued_type, str) and issued_type.lower() != token_type:
            raise ConnectorHttpError(
                "auth_failed",
                status_code=resp.status_code,
                message=f"Token endpoint issued a {issued_type} token for a {token_type} request",
            )

        expires_in = data.get("expires_in", 3600)
        try:
            expires_in_int = int(expires_in)
        except (TypeError, ValueError):
            expires_in_int = 3600

        return access_token, expires_in_int

    def _parse_course_dict(self, data: dict[str, Any], default_id: str = "") -> RemoteCourse:
        """Parse raw Open edX course dictionary into RemoteCourse.

        Args:
            data: Raw dictionary from Open edX API.
            default_id: Fallback external ID if omitted from data.

        Returns:
            RemoteCourse record.
        """
        course_id = str(data.get("id") or data.get("course_id") or default_id)
        title = str(data.get("name") or data.get("title") or "")
        short_code = str(data.get("number") or data.get("short_code") or "")
        starts_at = _parse_datetime(data.get("start") or data.get("starts_at"))
        ends_at = _parse_datetime(data.get("end") or data.get("ends_at"))
        return RemoteCourse(
            external_id=course_id,
            title=title,
            short_code=short_code,
            starts_at=starts_at,
            ends_at=ends_at,
        )

    def get_course(self, external_id: str) -> RemoteCourse | None:
        """Fetch course metadata from Open edX Courses API.

        Args:
            external_id: Open edX course ID (e.g. course-v1:Org+Num+Run).

        Returns:
            RemoteCourse record, or None if course returns 404.
        """
        path = f"/api/courses/v1/courses/{quote_plus(external_id)}"
        try:
            resp = self.client.get(path)
        except ConnectorHttpError as err:
            if err.error_code == "not_found" or err.status_code == 404:
                return None
            raise

        try:
            data = resp.json()
        except Exception as err:
            raise ConnectorHttpError(
                "invalid_payload",
                status_code=resp.status_code,
                message="Invalid course JSON payload",
            ) from err

        if not isinstance(data, dict):
            raise ConnectorHttpError(
                "invalid_payload",
                status_code=resp.status_code,
                message="Course data is not a JSON object",
            )

        return self._parse_course_dict(data, default_id=external_id)

    def iter_courses(self) -> Iterator[RemoteCourse]:
        """Iterate over all courses from Open edX catalogue.

        Yields:
            RemoteCourse records.
        """
        path_or_url: str | None = "/api/courses/v1/courses/?page_size=100"
        page_count = 0

        while path_or_url:
            page_count += 1
            if page_count > self.client.max_pages:
                raise ConnectorHttpError(
                    "too_large",
                    message="Exceeded maximum page count limit",
                )

            resp = self.client.get(path_or_url)
            try:
                data = resp.json()
            except Exception as err:
                raise ConnectorHttpError(
                    "invalid_payload",
                    status_code=resp.status_code,
                    message="Invalid course list JSON payload",
                ) from err

            if isinstance(data, dict):
                results = data.get("results", [])
                pagination = data.get("pagination", {})
                next_url = pagination.get("next") or data.get("next")
            elif isinstance(data, list):
                results = data
                next_url = None
            else:
                results = []
                next_url = None

            for item in results:
                if isinstance(item, dict):
                    yield self._parse_course_dict(item)

            path_or_url = next_url

    def iter_enrollments(self, course_external_id: str) -> Iterator[RemoteEnrollment]:
        """Iterate over course enrollments, merging learners and teaching staff.

        Args:
            course_external_id: Open edX course ID.

        Yields:
            RemoteEnrollment records.
        """
        encoded_course_id = quote_plus(course_external_id)

        # 1. Fetch teaching staff roster
        staff_usernames: set[str] = set()
        for role_name in ("staff", "instructor"):
            page = 1
            while True:
                if page > self.client.max_pages:
                    raise ConnectorHttpError(
                        "too_large",
                        message="Exceeded maximum page count limit",
                    )

                path = f"/courses/{encoded_course_id}/instructor/api/list_course_role_members"
                resp = self.client.post(
                    path,
                    json={"rolename": role_name, "page": page, "page_size": 100},
                )
                try:
                    data = resp.json()
                except Exception as err:
                    raise ConnectorHttpError(
                        "invalid_payload",
                        status_code=resp.status_code,
                        message="Invalid staff role members JSON payload",
                    ) from err

                # The LMS keys the members by role name. Any other shape is a failed job, never
                # an empty roster, because an empty roster would demote every officer.
                members = data.get(role_name) if isinstance(data, dict) else None
                if not isinstance(members, list):
                    raise ConnectorHttpError(
                        "invalid_payload",
                        status_code=resp.status_code,
                        message=f"Staff role members payload has no '{role_name}' list",
                    )

                for member in members:
                    if not isinstance(member, dict):
                        continue
                    username = member.get("username")
                    if username and isinstance(username, str):
                        staff_usernames.add(username)

                num_pages = data.get("num_pages")
                if not isinstance(num_pages, int) or page >= num_pages:
                    break
                page += 1

        # 2. Fetch learners from enrollment API
        seen_usernames: set[str] = set()
        path_or_url: str | None = (
            f"/api/enrollment/v1/enrollments?course_id={encoded_course_id}&page_size=100"
        )
        page_count = 0

        while path_or_url:
            page_count += 1
            if page_count > self.client.max_pages:
                raise ConnectorHttpError(
                    "too_large",
                    message="Exceeded maximum page count limit",
                )

            resp = self.client.get(path_or_url)
            try:
                data = resp.json()
            except Exception as err:
                raise ConnectorHttpError(
                    "invalid_payload",
                    status_code=resp.status_code,
                    message="Invalid enrollments JSON payload",
                ) from err

            if isinstance(data, dict):
                results = data.get("results", [])
                next_url = data.get("next")
            elif isinstance(data, list):
                results = data
                next_url = None
            else:
                results = []
                next_url = None

            for row in results:
                if not isinstance(row, dict):
                    continue
                user_val = row.get("user")
                if isinstance(user_val, dict):
                    username = user_val.get("username")
                elif user_val:
                    username = str(user_val)
                else:
                    username = None

                if not username or not isinstance(username, str):
                    continue

                if username in seen_usernames:
                    continue

                is_active = bool(row.get("is_active", True))

                if username in staff_usernames:
                    role: Literal["learner", "teaching_staff"] = "teaching_staff"
                    is_active = True
                else:
                    role = "learner"

                seen_usernames.add(username)
                yield RemoteEnrollment(
                    member=RemoteMember(username=username),
                    role=role,
                    is_active=is_active,
                )

            path_or_url = next_url

        # 3. Yield remaining teaching staff who were not in the enrollment list
        for username in sorted(staff_usernames):
            if username not in seen_usernames:
                seen_usernames.add(username)
                yield RemoteEnrollment(
                    member=RemoteMember(username=username),
                    role="teaching_staff",
                    is_active=True,
                )

    def iter_groups(self, course_external_id: str) -> Iterator[RemoteGroup]:
        """Iterate over course groups (cohorts and teams).

        Args:
            course_external_id: Open edX course ID.

        Yields:
            RemoteGroup records.
        """
        encoded_course_id = quote_plus(course_external_id)

        # 1. Cohorts
        cohort_page = 1
        while True:
            if cohort_page > self.client.max_pages:
                raise ConnectorHttpError(
                    "too_large",
                    message="Exceeded maximum page count limit",
                )

            path = (
                f"/api/cohorts/v1/courses/{encoded_course_id}/cohorts/"
                f"?page_size=100&page={cohort_page}"
            )
            resp = self.client.get(path)
            try:
                data = resp.json()
            except Exception as err:
                raise ConnectorHttpError(
                    "invalid_payload",
                    status_code=resp.status_code,
                    message="Invalid cohorts JSON payload",
                ) from err

            if isinstance(data, list):
                cohorts = data
            elif isinstance(data, dict):
                cohorts = data.get("results", [])
            else:
                cohorts = []

            if not cohorts:
                break

            for cohort in cohorts:
                if not isinstance(cohort, dict):
                    continue
                cohort_id = str(cohort.get("id", ""))
                cohort_name = str(cohort.get("name", ""))

                # Fetch cohort members
                user_page = 1
                cohort_members: list[RemoteMember] = []
                while True:
                    if user_page > self.client.max_pages:
                        raise ConnectorHttpError(
                            "too_large",
                            message="Exceeded maximum page count limit",
                        )

                    u_path = (
                        f"/api/cohorts/v1/courses/{encoded_course_id}/cohorts/{cohort_id}/users/"
                        f"?page_size=100&page={user_page}"
                    )
                    u_resp = self.client.get(u_path)
                    try:
                        u_data = u_resp.json()
                    except Exception as err:
                        raise ConnectorHttpError(
                            "invalid_payload",
                            status_code=u_resp.status_code,
                            message="Invalid cohort users JSON payload",
                        ) from err

                    has_next = False
                    num_pages: int | None = None
                    if isinstance(u_data, dict):
                        users_list = u_data.get("results", [])
                        has_next = bool(u_data.get("next"))
                        raw_pages = u_data.get("num_pages")
                        if isinstance(raw_pages, int):
                            num_pages = raw_pages
                    elif isinstance(u_data, list):
                        users_list = u_data
                    else:
                        users_list = []

                    for u_item in users_list:
                        if isinstance(u_item, dict):
                            u_name = u_item.get("username")
                        else:
                            u_name = str(u_item)
                        if u_name and isinstance(u_name, str):
                            cohort_members.append(RemoteMember(username=u_name))

                    if num_pages is not None:
                        if user_page >= num_pages:
                            break
                    elif has_next:
                        pass
                    elif len(users_list) < 100:
                        break

                    user_page += 1

                yield RemoteGroup(
                    kind="cohort",
                    external_id=cohort_id,
                    name=cohort_name,
                    members=tuple(cohort_members),
                )

            if len(cohorts) < 100:
                break
            cohort_page += 1

        # 2. Teams
        teams_path_or_url: str | None = (
            f"/api/team/v0/teams/?course_id={encoded_course_id}&page_size=100"
        )
        teams_page_count = 0

        while teams_path_or_url:
            teams_page_count += 1
            if teams_page_count > self.client.max_pages:
                raise ConnectorHttpError(
                    "too_large",
                    message="Exceeded maximum page count limit",
                )

            resp = self.client.get(teams_path_or_url)
            try:
                data = resp.json()
            except Exception as err:
                raise ConnectorHttpError(
                    "invalid_payload",
                    status_code=resp.status_code,
                    message="Invalid teams JSON payload",
                ) from err

            if isinstance(data, dict):
                teams = data.get("results", [])
                next_teams_url = data.get("next")
            elif isinstance(data, list):
                teams = data
                next_teams_url = None
            else:
                teams = []
                next_teams_url = None

            for team in teams:
                if not isinstance(team, dict):
                    continue
                team_id = str(team.get("id", ""))
                team_name = str(team.get("name", ""))

                # Fetch team memberships
                encoded_team_id = quote_plus(team_id)
                m_path_or_url: str | None = (
                    f"/api/team/v0/team_membership/?team_id={encoded_team_id}&page_size=100"
                )
                team_members: list[RemoteMember] = []
                m_page_count = 0

                while m_path_or_url:
                    m_page_count += 1
                    if m_page_count > self.client.max_pages:
                        raise ConnectorHttpError(
                            "too_large",
                            message="Exceeded maximum page count limit",
                        )

                    m_resp = self.client.get(m_path_or_url)
                    try:
                        m_data = m_resp.json()
                    except Exception as err:
                        raise ConnectorHttpError(
                            "invalid_payload",
                            status_code=m_resp.status_code,
                            message="Invalid team membership JSON payload",
                        ) from err

                    if isinstance(m_data, dict):
                        memberships = m_data.get("results", [])
                        m_next = m_data.get("next")
                    elif isinstance(m_data, list):
                        memberships = m_data
                        m_next = None
                    else:
                        memberships = []
                        m_next = None

                    for m_item in memberships:
                        if not isinstance(m_item, dict):
                            continue
                        user_val = m_item.get("user")
                        if isinstance(user_val, dict):
                            username = user_val.get("username")
                        elif user_val:
                            username = str(user_val)
                        elif "username" in m_item:
                            username = m_item.get("username")
                        else:
                            username = None
                        if username and isinstance(username, str):
                            team_members.append(RemoteMember(username=username))

                    m_path_or_url = m_next

                yield RemoteGroup(
                    kind="team",
                    external_id=team_id,
                    name=team_name,
                    members=tuple(team_members),
                )

            teams_path_or_url = next_teams_url

    def resolve_user_ids(self, usernames: Sequence[str]) -> dict[str, str]:
        """Resolve Open edX usernames to upstream numeric user account IDs.

        Args:
            usernames: Sequence of usernames to resolve.

        Returns:
            Mapping of username to upstream numeric account ID as a string.
        """
        resolved: dict[str, str] = {}
        usernames_list = [u for u in usernames if u]
        if not usernames_list:
            return resolved

        for batch in _username_batches(usernames_list):
            batch_set = set(batch)
            encoded_param = ",".join(quote_plus(u) for u in batch)
            path = f"/api/user/v1/accounts?username={encoded_param}"
            resp = self.client.get(path)
            try:
                data = resp.json()
            except Exception as err:
                raise ConnectorHttpError(
                    "invalid_payload",
                    status_code=resp.status_code,
                    message="Invalid accounts JSON payload",
                ) from err

            if isinstance(data, list):
                accounts = data
            elif isinstance(data, dict):
                accounts = data.get("results", [])
            else:
                accounts = []

            for acc in accounts:
                if not isinstance(acc, dict):
                    continue
                acc_username = acc.get("username")
                acc_id = acc.get("id")
                # Only accept accounts whose username was in the requested batch
                if acc_username and acc_username in batch_set and acc_id is not None:
                    resolved[str(acc_username)] = str(acc_id)

        return resolved

    def check(self) -> list[str]:
        """Verify upstream Open edX credentials and API reachability.

        Returns:
            List of diagnostic finding messages, empty if healthy.
        """
        findings: list[str] = []

        # 1. Check that both token types can be issued. The roster, courses and enrolments use
        # JWT, Teams uses Bearer, and a sync needs both.
        for token_type in (TOKEN_TYPE_BEARER, TOKEN_TYPE_JWT):
            try:
                self.client.get_access_token(token_type, self.get_token)
            except ConnectorHttpError as err:
                findings.append(
                    f"OAuth2 authentication failed ({token_type}): [{err.error_code}] {err.message}"
                )
                return findings
            except Exception as err:
                findings.append(
                    f"OAuth2 authentication failed ({token_type}): {type(err).__name__}"
                )
                return findings

        # 2. Check API endpoint reachability
        try:
            self.client.get("/api/courses/v1/courses/?page_size=1")
        except ConnectorHttpError as err:
            findings.append(f"Courses API check failed: [{err.error_code}] {err.message}")
        except Exception as err:
            findings.append(f"Courses API check failed: {type(err).__name__}")

        # 3. Prove the enrolment permission: the staff credential is refused without it (403)
        course_id = (
            Course.objects.filter(connector=self.connector, tracked=True)
            .values_list("external_id", flat=True)
            .first()
        )
        if course_id:
            try:
                self.client.get(
                    "/api/enrollment/v1/enrollments",
                    params={"course_id": course_id, "page_size": 1},
                )
            except ConnectorHttpError as err:
                findings.append(f"Enrollments API check failed: [{err.error_code}] {err.message}")
            except Exception as err:
                findings.append(f"Enrollments API check failed: {type(err).__name__}")

        return findings


__all__ = [
    "OPENEDX_ALLOWLIST",
    "OpenEdxConnectorAdapter",
    "token_type_for_path",
]
