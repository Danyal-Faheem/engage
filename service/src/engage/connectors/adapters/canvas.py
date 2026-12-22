"""Canvas REST v1 connector adapter for course catalogue, enrolments, and sections."""

from __future__ import annotations

import json
import re
import urllib.parse
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

import requests
from django.conf import settings

from engage.connectors.http import (
    NO_SECRET_HINT,
    ConnectorHttpClient,
    ConnectorHttpError,
    _extract_next_link,
    endpoint_template,
)
from engage.connectors.models import EXTERNAL_ID_PATTERN, Connector
from engage.http_guard import origin_of

from .base import (
    Capability,
    ConnectorAdapter,
    RemoteCourse,
    RemoteEnrollment,
    RemoteGroup,
    RemoteMember,
)

if TYPE_CHECKING:
    from engage.lti.models import LTIContext

_CANVAS_ID = EXTERNAL_ID_PATTERN
CANVAS_ALLOWLIST: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("GET", re.compile(r"^/api/v1/accounts/[A-Za-z0-9][A-Za-z0-9:_-]*/courses$")),
    ("GET", re.compile(r"^/api/v1/courses/[A-Za-z0-9][A-Za-z0-9:_-]*$")),
    ("GET", re.compile(r"^/api/v1/courses/[A-Za-z0-9][A-Za-z0-9:_-]*/enrollments$")),
    ("GET", re.compile(r"^/api/v1/courses/[A-Za-z0-9][A-Za-z0-9:_-]*/sections$")),
)


def _parse_date(value: Any) -> datetime | None:
    """Parse one Canvas ISO-8601 date as an aware datetime.

    Args:
        value: Candidate date value from Canvas.

    Returns:
        An aware datetime, or None for an absent or invalid value.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _valid_id(value: Any, *, max_length: int = 512) -> str | None:
    """Return a valid single-segment Canvas identifier, if present.

    Args:
        value: Candidate identifier from Canvas.
        max_length: Maximum length accepted by the Engage field using the ID.

    Returns:
        A valid identifier string, or None.
    """
    if isinstance(value, bool) or not isinstance(value, str | int):
        return None
    result = str(value)
    return result if len(result) <= max_length and _CANVAS_ID.fullmatch(result) else None


def _username(value: Any) -> str:
    """Return a bounded Canvas login ID when supplied.

    Args:
        value: Optional embedded Canvas user object.

    Returns:
        A trimmed login ID that fits the ExternalUser username field, or ``""``.
    """
    if not isinstance(value, dict):
        return ""
    candidate = value.get("login_id")
    if isinstance(candidate, str):
        candidate = candidate.strip()
        if (
            candidate
            and len(candidate) <= 255
            and not any(char in candidate for char in "\x00\r\n")
        ):
            return candidate
    return ""


class CanvasConnectorAdapter(ConnectorAdapter):
    """Read-only Canvas REST v1 adapter using an institution-scoped access token."""

    def __init__(
        self,
        connector: Connector,
        client: ConnectorHttpClient | None = None,
    ) -> None:
        """Initialize the adapter.

        Args:
            connector: Canvas connector with an institutional API access token.
            client: Optional preconfigured HTTP client, mainly for tests.
        """
        self.connector = connector
        if client is None:
            client = ConnectorHttpClient(connector=connector, allowlist=CANVAS_ALLOWLIST)
        self.client = client
        self._enrollment_cache_course: str | None = None
        self._enrollment_cache: list[tuple[RemoteEnrollment, str | None]] = []

    def capabilities(self) -> frozenset[Capability]:
        """Return Canvas roster and section sync capabilities.

        Returns:
            The capabilities supported by Canvas.
        """
        return frozenset(
            {
                Capability.COURSE_CATALOGUE,
                Capability.ENROLLMENTS,
                Capability.COURSE_STAFF,
                Capability.GROUPS,
                Capability.USER_IDS_IN_ROSTER,
            }
        )

    def external_course_id_for(self, context: LTIContext) -> str | None:
        """Return the Canvas REST course ID captured on ``context``, never ``context_id``.

        Args:
            context: LTI context from a launch.

        Returns:
            ``context.lms_course_id`` or ``None`` when absent.
        """
        return context.lms_course_id or None

    def _base_url(self) -> str:
        """Return the base URL selected by ConnectorHttpClient.

        Returns:
            The internal URL when configured, otherwise the public connector URL.
        """
        return (self.connector.internal_base_url or self.connector.base_url).rstrip("/")

    def _request_target(self, full_url: str) -> str:
        """Strip a configured connector base path prefix so allowlist and resolution stay relative.

        Args:
            full_url: Absolute URL targeting either the public or internal connector origin.

        Returns:
            Path-and-query relative to the connector base.

        Raises:
            ConnectorHttpError: If the URL origin/prefix does not match a configured base URL or
                the stripped path starts with ``//``.
        """
        parts = urllib.parse.urlsplit(full_url)
        url_origin = origin_of(full_url)
        matched_origin = False
        for base in (self.connector.internal_base_url, self.connector.base_url):
            if not base:
                continue
            base_parts = urllib.parse.urlsplit(base.rstrip("/"))
            if url_origin != origin_of(base):
                continue
            matched_origin = True
            prefix = base_parts.path.rstrip("/")
            if not prefix:
                rel_path = parts.path or "/"
            elif parts.path == prefix:
                rel_path = "/"
            elif parts.path.startswith(f"{prefix}/"):
                rel_path = parts.path[len(prefix) :]
            else:
                continue
            if rel_path.startswith("//"):
                raise ConnectorHttpError(
                    "forbidden",
                    message="Canvas pagination URL contains an unsafe relative path",
                    endpoint=endpoint_template("GET", full_url),
                )
            return f"{rel_path}?{parts.query}" if parts.query else rel_path
        if matched_origin:
            raise ConnectorHttpError(
                "forbidden",
                message="Canvas pagination URL is outside the connector path prefix",
                endpoint=endpoint_template("GET", full_url),
            )
        raise ConnectorHttpError(
            "forbidden",
            message="Canvas pagination URL is outside the connector origin",
            endpoint=endpoint_template("GET", full_url),
        )

    def _get(
        self,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> requests.Response:
        """Issue one read request with the static token attached only to this request.

        Args:
            path_or_url: Allowlisted Canvas path or same-origin pagination URL.
            params: Initial query parameters; continuation URLs pass None.

        Returns:
            The buffered HTTP response.

        Raises:
            ConnectorHttpError: If credentials are missing or the request fails.
        """
        token = self.connector.client_secret
        if not token:
            raise ConnectorHttpError(
                "auth_failed",
                message="Canvas access token is not configured",
                hint=NO_SECRET_HINT,
            )
        return self.client.get(
            path_or_url,
            params=params,
            headers={"Authorization": f"Bearer {token}"},
            authenticate=False,
        )

    def _account_id(self) -> str:
        """Return the configured Canvas account ID, defaulting to the root account.

        Returns:
            One validated account path segment.

        Raises:
            ConnectorHttpError: If the configured account ID is invalid.
        """
        account_id = _valid_id(self.connector.external_account_id or "self", max_length=64)
        if account_id is None:
            raise ConnectorHttpError(
                "invalid_payload", message="Canvas account ID must be one valid path segment"
            )
        return account_id

    def _validate_course_id(self, course_external_id: str) -> str:
        """Validate a course ID before using it in a REST path.

        Args:
            course_external_id: Candidate Canvas course ID.

        Returns:
            The validated course ID.

        Raises:
            ConnectorHttpError: If the value is not one bounded path segment.
        """
        if (
            not isinstance(course_external_id, str)
            or len(course_external_id) > 255
            or not _CANVAS_ID.fullmatch(course_external_id)
        ):
            raise ConnectorHttpError(
                "invalid_payload", message="Canvas course ID must be one valid path segment"
            )
        return course_external_id

    @staticmethod
    def _json(response: requests.Response, message: str, endpoint: str) -> Any:
        """Decode a bounded Canvas JSON response.

        Args:
            response: Buffered response from ConnectorHttpClient.
            message: Safe error message for malformed JSON.
            endpoint: Safe endpoint label.

        Returns:
            Decoded JSON payload.

        Raises:
            ConnectorHttpError: If the response is not valid JSON.
        """
        try:
            return json.loads(response.content)
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise ConnectorHttpError(
                "invalid_payload",
                status_code=response.status_code,
                message=message,
                endpoint=endpoint,
            ) from exc

    def _iter_pages(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        max_pages: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield object rows from a same-origin Canvas Link-paginated endpoint.

        Args:
            path: Allowlisted Canvas API path.
            params: Query parameters for the first request only.
            max_pages: Optional page cap, further bounded by the client's maximum.

        Yields:
            Canvas object rows.

        Raises:
            ConnectorHttpError: If pagination cycles, changes origin, exceeds a cap, or returns
                malformed JSON.
        """
        current_url = urljoin(f"{self._base_url()}/", path.lstrip("/"))
        try:
            allowed_origins = {
                origin_of(self.connector.base_url),
                origin_of(self.connector.internal_base_url or self.connector.base_url),
            }
        except ValueError as exc:
            raise ConnectorHttpError(
                "forbidden", message="Canvas pagination URL is malformed"
            ) from exc
        seen: set[str] = set()
        page_params = params
        page_limit = (
            self.client.max_pages if max_pages is None else min(self.client.max_pages, max_pages)
        )

        for _ in range(page_limit):
            request_url = current_url
            if page_params:
                parts = urllib.parse.urlsplit(request_url)
                query = urllib.parse.urlencode(page_params, doseq=True)
                request_url = urllib.parse.urlunsplit(
                    (parts.scheme, parts.netloc, parts.path, query, parts.fragment)
                )
            seen_key = self._request_target(request_url)
            if seen_key in seen:
                raise ConnectorHttpError(
                    "invalid_payload",
                    message="Canvas pagination cycle detected",
                    endpoint=endpoint_template("GET", request_url),
                )
            seen.add(seen_key)

            response = self._get(self._request_target(current_url), params=page_params)
            page_params = None
            endpoint = endpoint_template("GET", current_url)
            rows = self._json(response, "Canvas response is not valid JSON", endpoint)
            if not isinstance(rows, list):
                raise ConnectorHttpError(
                    "invalid_payload",
                    status_code=response.status_code,
                    message="Canvas endpoint did not return a list",
                    endpoint=endpoint,
                )
            for row in rows:
                if not isinstance(row, dict):
                    raise ConnectorHttpError(
                        "invalid_payload",
                        status_code=response.status_code,
                        message="Canvas endpoint returned a malformed row",
                        endpoint=endpoint,
                    )
                yield row

            next_link = _extract_next_link(response.headers.get("Link", ""))
            if next_link is None:
                return
            next_url = urljoin(current_url, next_link)
            try:
                parts = urllib.parse.urlsplit(next_url)
                if (
                    parts.username is not None
                    or parts.password is not None
                    or "@" in parts.netloc
                    or "#" in next_link
                    or "#" in next_url
                    or parts.fragment
                ):
                    raise ConnectorHttpError(
                        "forbidden",
                        message="Canvas pagination URL contains unsafe URL components",
                        endpoint=endpoint,
                    )
                if origin_of(next_url) not in allowed_origins:
                    raise ConnectorHttpError(
                        "forbidden",
                        message="Canvas pagination URL is outside the connector origin",
                        endpoint=endpoint_template("GET", next_url),
                    )
            except ValueError as exc:
                raise ConnectorHttpError(
                    "forbidden",
                    message="Canvas pagination URL is malformed",
                    endpoint=endpoint,
                ) from exc
            current_url = next_url
        raise ConnectorHttpError("too_large", message="Exceeded maximum Canvas page count limit")

    @staticmethod
    def _course(data: Mapping[str, Any]) -> RemoteCourse:
        """Map a Canvas course, using term dates when course dates are unset.

        Args:
            data: Canvas course object.

        Returns:
            A RemoteCourse record.

        Raises:
            ConnectorHttpError: If the course ID or text fields cannot be mirrored safely.
        """
        external_id = _valid_id(data.get("id"), max_length=255)
        if external_id is None:
            raise ConnectorHttpError("invalid_payload", message="Canvas course has no valid ID")
        title = data.get("name") or ""
        short_code = data.get("course_code") or ""
        if not isinstance(title, str) or len(title) > 500:
            raise ConnectorHttpError("invalid_payload", message="Canvas course name is invalid")
        if not isinstance(short_code, str) or len(short_code) > 255:
            raise ConnectorHttpError("invalid_payload", message="Canvas course code is invalid")
        term = data.get("term")
        term = term if isinstance(term, dict) else {}
        return RemoteCourse(
            external_id=external_id,
            title=title,
            short_code=short_code,
            starts_at=_parse_date(data.get("start_at")) or _parse_date(term.get("start_at")),
            ends_at=_parse_date(data.get("end_at")) or _parse_date(term.get("end_at")),
        )

    def get_course(self, external_id: str) -> RemoteCourse | None:
        """Fetch a Canvas course by ID.

        Args:
            external_id: Single-segment Canvas course ID.

        Returns:
            Course metadata, or None for a missing or deleted course.

        Raises:
            ConnectorHttpError: If the ID is invalid, authorization fails, or the payload is
                malformed.
        """
        course_id = self._validate_course_id(external_id)
        path = f"/api/v1/courses/{course_id}"
        try:
            response = self._get(path, params={"include[]": "term"})
        except ConnectorHttpError as exc:
            if exc.error_code == "not_found" or exc.status_code == 404:
                return None
            raise
        endpoint = endpoint_template("GET", path)
        data = self._json(response, "Canvas course response is not valid JSON", endpoint)
        if not isinstance(data, dict):
            raise ConnectorHttpError(
                "invalid_payload",
                status_code=response.status_code,
                message="Canvas course response is not an object",
                endpoint=endpoint,
            )
        if data.get("workflow_state") == "deleted":
            return None
        return self._course(data)

    def iter_courses(self) -> Iterator[RemoteCourse]:
        """Iterate through visible Canvas courses in the selected account.

        Yields:
            Course records excluding deleted courses.

        Raises:
            ConnectorHttpError: If credentials, pagination, or a course payload is invalid.
        """
        account_id = self._account_id()
        for row in self._iter_pages(
            f"/api/v1/accounts/{account_id}/courses",
            params={"include[]": "term", "per_page": 100},
        ):
            if row.get("workflow_state") != "deleted":
                yield self._course(row)

    def _enrollments(self, course_external_id: str) -> list[tuple[RemoteEnrollment, str | None]]:
        """Fetch and cache at most the configured enrollment ceiling plus one row.

        Args:
            course_external_id: Canvas course ID.

        Returns:
            Enrollment records with their optional Canvas section IDs.

        Raises:
            ConnectorHttpError: If the ID is invalid or roster paging fails.
        """
        course_id = self._validate_course_id(course_external_id)
        if course_id == self._enrollment_cache_course:
            return self._enrollment_cache

        limit = max(0, int(getattr(settings, "ENGAGE_SYNC_MAX_ENROLLMENTS", 50000))) + 1
        rows: list[tuple[RemoteEnrollment, str | None]] = []
        staff_types = {"TeacherEnrollment", "TaEnrollment", "DesignerEnrollment"}
        endpoint = endpoint_template("GET", f"/api/v1/courses/{course_id}/enrollments")
        for row in self._iter_pages(
            f"/api/v1/courses/{course_id}/enrollments",
            params={"per_page": 100},
            max_pages=self.client.max_pages,
        ):
            enrollment_type = row.get("type")
            if enrollment_type == "ObserverEnrollment":
                continue
            if enrollment_type == "StudentEnrollment":
                role = "learner"
            elif enrollment_type in staff_types:
                role = "teaching_staff"
            else:
                continue
            user_id = _valid_id(row.get("user_id"))
            if user_id is None:
                continue
            section_id = _valid_id(row.get("course_section_id"))
            states = {
                state.lower()
                for state in (row.get("enrollment_state"), row.get("workflow_state"))
                if isinstance(state, str)
            }
            is_active = states == {"active"}
            rows.append(
                (
                    RemoteEnrollment(
                        member=RemoteMember(
                            username=_username(row.get("user")), external_user_id=user_id
                        ),
                        role=role,  # type: ignore[arg-type]
                        is_active=is_active,
                    ),
                    section_id,
                )
            )
            if len(rows) >= limit:
                raise ConnectorHttpError(
                    "too_large",
                    message="Canvas roster exceeded maximum enrollment limit",
                    endpoint=endpoint,
                )

        self._enrollment_cache_course = course_id
        self._enrollment_cache = rows
        return rows

    def iter_enrollments(self, course_external_id: str) -> Iterator[RemoteEnrollment]:
        """Iterate learner and staff enrollments, excluding observers.

        Args:
            course_external_id: Canvas course ID.

        Yields:
            Learner and staff enrollment records with upstream user IDs.
        """
        yield from (record for record, _section_id in self._enrollments(course_external_id))

    def iter_groups(self, course_external_id: str) -> Iterator[RemoteGroup]:
        """Mirror Canvas sections and their cached active enrolled members.

        Args:
            course_external_id: Canvas course ID.

        Yields:
            One section group per Canvas course section.

        Raises:
            ConnectorHttpError: If IDs, pagination, or section payloads are invalid.
        """
        course_id = self._validate_course_id(course_external_id)
        enrollment_rows = self._enrollments(course_id)
        members_by_section: dict[str, list[RemoteMember]] = defaultdict(list)
        for enrollment, section_id in enrollment_rows:
            if (
                enrollment.is_active
                and section_id is not None
                and enrollment.member.external_user_id is not None
            ):
                members_by_section[section_id].append(enrollment.member)

        for row in self._iter_pages(
            f"/api/v1/courses/{course_id}/sections", params={"per_page": 100}
        ):
            section_id = _valid_id(row.get("id"), max_length=255)
            if section_id is None:
                raise ConnectorHttpError(
                    "invalid_payload", message="Canvas section has no valid ID"
                )
            name = row.get("name") or section_id
            if not isinstance(name, str) or len(name) > 255:
                raise ConnectorHttpError(
                    "invalid_payload", message="Canvas section name is invalid"
                )
            yield RemoteGroup(
                kind="section",
                external_id=section_id,
                name=name,
                members=tuple(members_by_section.get(section_id, ())),
            )

    def resolve_user_ids(self, usernames: Sequence[str]) -> dict[str, str]:
        """Return no mapping because Canvas enrollments include user IDs directly.

        Args:
            usernames: Usernames that need lookup.

        Returns:
            An empty mapping.
        """
        return {}

    def check(self) -> list[str]:
        """Verify Canvas API credentials with one catalogue request.

        One page is enough, also when it is empty and has a link to more.

        Returns:
            A list of safe diagnostic findings, empty when the request succeeds.
        """
        try:
            path = f"/api/v1/accounts/{self._account_id()}/courses"
            endpoint = endpoint_template("GET", path)
            response = self._get(path, params={"per_page": 1})
            if not isinstance(
                self._json(response, "Canvas response is not valid JSON", endpoint), list
            ):
                raise ConnectorHttpError(
                    "invalid_payload", message="Canvas endpoint did not return a list"
                )
        except ConnectorHttpError as exc:
            hint = f". {exc.hint}" if exc.hint else ""
            return [f"Canvas API check failed: {exc.error_code}{hint}"]
        return []


__all__ = ["CANVAS_ALLOWLIST", "CanvasConnectorAdapter"]
