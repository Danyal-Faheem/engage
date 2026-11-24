"""Moodle connector adapter over the Moodle web-service REST protocol.

Spike findings (7.0, verified on Moodle 4.5.15+ and 5.3+, PostgreSQL, 2026-11):

Transport
  ``POST {base}/webservice/rest/server.php`` with form fields ``wstoken``, ``wsfunction`` and
  ``moodlewsrestformat=json``. The token travels only in the POST body, never in a URL or a log
  line (the HTTP client logs the URL without a query string and never the body). Without
  ``moodlewsrestformat`` Moodle answers in XML, so the adapter always sends it.

Errors arrive as HTTP 200 with ``{"exception", "errorcode", "message"}``. The ``message`` can carry
SQL text, so it is never copied into an error or a log. Observed codes: ``invalidtoken`` (also an
empty token), ``accessexception`` (expired token, missing ``webservice/rest:use``, function not in
the service, service disabled or user not authorised: indistinguishable), ``wsaccessusersuspended``,
``wsaccessusernologin``, ``nopermissions``, ``errorcoursecontextnotvalid``, ``invalidrecord``
(unknown course), ``invalidparameter``, ``invaliduserfield``. With web services or the REST
protocol disabled Moodle answers HTTP 403 with an empty body. An expired token is deleted when
used, so the connector must be re-provisioned. An ``auth=nologin`` user cannot hold a token.

Capabilities (system-level role, same on 4.5 and 5.3)
  ``webservice/rest:use``; ``moodle/course:view``; ``moodle/course:enrolreview`` (also covers
  ``viewparticipants``); ``moodle/user:viewdetails``; ``moodle/site:accessallgroups``;
  ``moodle/cohort:view``; optionally ``moodle/course:viewhiddencourses``. Not needed:
  ``moodle/role:review``, ``moodle/user:viewalldetails``. ``moodle/course:managegroups`` (a write
  capability) is required by ``core_group_get_course_groups`` and ``core_group_get_group_members``,
  so this adapter does not call them; groups come from the roster rows.

``core_enrol_get_enrolled_users``
  ``userfields=id,roles,groups`` returns ``id`` and ``fullname`` (always, so it is personal data
  that arrives unrequested and is dropped), ``roles`` (``shortname``) and ``groups`` (``id``,
  ``name``; omitted when empty). ``username`` is dropped without ``viewalldetails``, so rosters
  carry the Moodle user id only (``USER_IDS_IN_ROSTER``). There is no suspended field: the default
  list includes suspended and expired enrolments, ``onlyactive=1`` lists the active ones, so
  activity is the difference of two passes. ``limitfrom`` is a row offset. Silent failures with
  HTTP 200: without ``viewdetails`` 4.5 returns only course contacts and 5.3 returns rows with no
  ``roles``; in a separate-groups course without ``accessallgroups`` the list is empty. The
  adapter treats rows without a ``roles`` key as an error, and the sync worker's empty-roster and
  shrink guards stop an empty or collapsed roster from removing members.
  Consequence: a group with no enrolled members is not seen (accepted).

Catalogue
  ``core_course_get_courses_by_field`` takes ``field`` and ``value``; with no filter it returns
  every course in one payload, with no pagination and no field selection (about 1.7 KB per course,
  489 KB for 303 courses), so this client's size cap is raised to ``MAX_RESPONSE_BYTES``. It also
  returns the site course (id 1), which is skipped. Dates are epoch seconds, 0 meaning unset.

Cohorts
  ``core_cohort_search_cohorts`` (``query``, ``context[contextid]=1``, ``includes=all``,
  ``limitfrom``, ``limitnum``) returns ``{"cohorts": [...]}`` and no total. ``limitfrom`` there is a
  PAGE index, unlike the roster's row offset, so paging stops at the first short page.
  ``core_cohort_get_cohort_members(cohortids)`` returns ``[{cohortid, userids}]`` with only
  ``moodle/cohort:view``. Hidden cohorts are returned too.

Identity
  The Moodle LTI ``sub`` is ``$USER->id`` and equals the web-service ``id``, so a roster id can
  be linked to an LTI-only user (``LTI_SUBJECT_IS_USER_ID``).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from django.conf import settings

from engage.connectors.http import ConnectorHttpClient, ConnectorHttpError
from engage.connectors.models import Connector, Course
from engage.lti.models import LTIRegistration

if TYPE_CHECKING:
    from engage.lti.models import LTIContext

from .base import (
    Capability,
    ConnectorAdapter,
    RemoteCourse,
    RemoteEnrollment,
    RemoteGroup,
    RemoteMember,
    RemoteSiteGroup,
)

logger = logging.getLogger(__name__)

WS_PATH = "/webservice/rest/server.php"
MOODLE_ALLOWLIST: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("POST", re.compile(r"/webservice/rest/server\.php")),
)
# The exact web-service functions the adapter may call. The service on the Moodle side declares
# the same list (local_engage db/services.php).
MOODLE_FUNCTIONS: frozenset[str] = frozenset(
    {
        "core_course_get_courses_by_field",
        "core_enrol_get_enrolled_users",
        "core_cohort_search_cohorts",
        "core_cohort_get_cohort_members",
    }
)
SITE_COURSE_ID = "1"
ROSTER_PAGE_SIZE = 500
COHORT_PAGE_SIZE = 100
COHORT_MEMBER_BATCH = 50
# The unfiltered course list has no pagination: 303 courses are 489 KB. 16 MB covers roughly
# 9000 courses; beyond that the call fails as too_large rather than growing without bound.
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
# Every other call (roster pages of 500 rows, cohort pages) is small; it keeps the default cap.
DEFAULT_RESPONSE_BYTES = 5 * 1024 * 1024

_ERROR_CODES: dict[str, str] = {
    "invalidtoken": "auth_failed",
    "accessexception": "forbidden",
    "nopermissions": "forbidden",
    "required_capability_exception": "forbidden",
    "wsaccessusersuspended": "forbidden",
    "wsaccessusernologin": "forbidden",
    "errorcoursecontextnotvalid": "forbidden",
    "invalidrecord": "not_found",
    "invalidparameter": "invalid_payload",
    "invaliduserfield": "invalid_payload",
}


def _flatten(prefix: str, value: Any, out: dict[str, str]) -> None:
    """Flatten nested params into Moodle's ``a[0][b]=c`` form fields.

    Args:
        prefix: Field name so far.
        value: Scalar, list or mapping.
        out: Destination mapping.
    """
    if isinstance(value, Mapping):
        for key, inner in value.items():
            _flatten(f"{prefix}[{key}]", inner, out)
    elif isinstance(value, list | tuple):
        for index, inner in enumerate(value):
            _flatten(f"{prefix}[{index}]", inner, out)
    elif isinstance(value, bool):
        out[prefix] = "1" if value else "0"
    else:
        out[prefix] = str(value)


def _epoch(value: Any) -> datetime | None:
    """Convert Moodle epoch seconds to an aware datetime.

    Args:
        value: Seconds since the epoch; 0, empty or invalid means unset.

    Returns:
        UTC datetime or None.
    """
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(seconds, tz=UTC) if seconds > 0 else None


class MoodleConnectorAdapter(ConnectorAdapter):
    """LMS connector adapter for Moodle 4.5+ over web-service REST."""

    def __init__(self, connector: Connector, client: ConnectorHttpClient | None = None) -> None:
        """Initialize the adapter.

        Args:
            connector: Target Connector; ``client_secret_env`` names the env var holding the
                web-service token.
            client: Optional pre-configured client (tests).
        """
        self.connector = connector
        if client is None:
            use_guard = not bool(connector.internal_base_url) and (
                bool(connector.client_secret_encrypted)
                or (
                    connector.registration_id is not None
                    and connector.registration is not None
                    and connector.registration.source == LTIRegistration.Source.DYNAMIC
                )
            )
            client = ConnectorHttpClient(
                connector=connector,
                allowlist=MOODLE_ALLOWLIST,
                max_bytes=DEFAULT_RESPONSE_BYTES,
                guarded=use_guard,
            )
        self.client = client
        self._rosters: dict[str, tuple[list[dict[str, Any]], set[str]]] = {}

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
                Capability.USER_IDS_IN_ROSTER,
                Capability.SITE_GROUPS,
                Capability.LTI_SUBJECT_IS_USER_ID,
            }
        )

    def external_course_id_for(self, context: LTIContext) -> str | None:
        """Return the Moodle course ID carried in the LTI context.

        Args:
            context: LTI context from a launch.

        Returns:
            ``context.context_id`` or ``None`` when blank.
        """
        return context.context_id or None

    @staticmethod
    def _staff_roles() -> frozenset[str]:
        """Return the Moodle role shortnames that map to teaching staff."""
        return frozenset(
            getattr(settings, "ENGAGE_MOODLE_STAFF_ROLES", ("editingteacher", "teacher"))
        )

    @staticmethod
    def _learner_roles() -> frozenset[str]:
        """Return the Moodle role shortnames that map to learners."""
        return frozenset(getattr(settings, "ENGAGE_MOODLE_LEARNER_ROLES", ("student",)))

    def _call(self, function: str, params: Mapping[str, Any] | None = None) -> Any:
        """Call one allowlisted web-service function.

        Args:
            function: Web-service function name; must be in MOODLE_FUNCTIONS.
            params: Function parameters, flattened into form fields.

        Returns:
            Decoded JSON (a list or an object).

        Raises:
            ConnectorHttpError: For an unlisted function, a missing token, a Moodle error
                (mapped to the stable codes) or a payload that is not JSON.
        """
        endpoint = f"POST {WS_PATH} [{function}]"
        if function not in MOODLE_FUNCTIONS:
            raise ConnectorHttpError(
                "forbidden", message="Function not in connector allowlist", endpoint=endpoint
            )
        token = self.connector.client_secret
        if not token:
            raise ConnectorHttpError(
                "auth_failed",
                message="Moodle web-service token is not configured",
                endpoint=endpoint,
            )
        fields: dict[str, str] = {}
        for name, value in (params or {}).items():
            _flatten(name, value, fields)
        data = {
            **fields,
            "wstoken": token,
            "wsfunction": function,
            "moodlewsrestformat": "json",
        }
        try:
            response = self.client.post(WS_PATH, data=data)
        except ConnectorHttpError as err:
            if err.error_code == "forbidden" and err.status_code == 403:
                raise ConnectorHttpError(
                    "forbidden",
                    status_code=403,
                    message="Moodle web services or the REST protocol are disabled",
                    endpoint=endpoint,
                ) from err
            raise
        try:
            payload = json.loads(response.content)
        except ValueError as err:
            raise ConnectorHttpError(
                "invalid_payload",
                status_code=response.status_code,
                message="Moodle returned a non-JSON response",
                endpoint=endpoint,
            ) from err
        if isinstance(payload, dict) and "exception" in payload:
            code = str(payload.get("errorcode", ""))
            raise ConnectorHttpError(
                _ERROR_CODES.get(code, "upstream_error"),
                status_code=response.status_code,
                message=f"Moodle error {code[:60]}" if code else "Moodle error",
                endpoint=endpoint,
            )
        return payload

    @staticmethod
    def _course_from(data: Mapping[str, Any]) -> RemoteCourse:
        """Build a RemoteCourse from a Moodle course record."""
        return RemoteCourse(
            external_id=str(data["id"]),
            title=str(data.get("fullname") or data.get("displayname") or ""),
            short_code=str(data.get("shortname") or ""),
            starts_at=_epoch(data.get("startdate")),
            ends_at=_epoch(data.get("enddate")),
        )

    def _courses(self, params: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Fetch course records and drop the site course.

        Args:
            params: Parameters for core_course_get_courses_by_field.

        Returns:
            Course records.

        Raises:
            ConnectorHttpError: If the payload shape is wrong.
        """
        # Only the unfiltered catalogue call is unpaginated and large; it gets the raised cap.
        previous = self.client.max_bytes
        if not params:
            self.client.max_bytes = MAX_RESPONSE_BYTES
        try:
            payload = self._call("core_course_get_courses_by_field", params)
        finally:
            self.client.max_bytes = previous
        courses = payload.get("courses") if isinstance(payload, dict) else None
        if not isinstance(courses, list):
            raise ConnectorHttpError("invalid_payload", message="Course payload has no list")
        return [
            c
            for c in courses
            if isinstance(c, dict) and "id" in c and str(c["id"]) != SITE_COURSE_ID
        ]

    def get_course(self, external_id: str) -> RemoteCourse | None:
        """Fetch one course.

        Args:
            external_id: Moodle course id.

        Returns:
            The course, or None when Moodle returns no such course.
        """
        if not external_id.isdigit() or external_id == SITE_COURSE_ID:
            return None
        records = self._courses({"field": "id", "value": external_id})
        for record in records:
            if str(record["id"]) == external_id:
                return self._course_from(record)
        return None

    def iter_courses(self) -> Iterator[RemoteCourse]:
        """Iterate over every visible course.

        Yields:
            RemoteCourse records.
        """
        for record in self._courses({}):
            yield self._course_from(record)

    def _roster_page(
        self, course_id: str, offset: int, *, only_active: bool, fields: str
    ) -> list[dict[str, Any]]:
        """Fetch one page of enrolled users.

        Args:
            course_id: Moodle course id.
            offset: Row offset.
            only_active: Whether to list active enrolments only.
            fields: ``userfields`` option value.

        Returns:
            Row dictionaries.

        Raises:
            ConnectorHttpError: If the payload is not a list of objects.
        """
        options = [
            {"name": "userfields", "value": fields},
            {"name": "limitfrom", "value": offset},
            {"name": "limitnumber", "value": ROSTER_PAGE_SIZE},
        ]
        if only_active:
            options.append({"name": "onlyactive", "value": 1})
        payload = self._call(
            "core_enrol_get_enrolled_users", {"courseid": course_id, "options": options}
        )
        if not isinstance(payload, list):
            raise ConnectorHttpError("invalid_payload", message="Roster payload is not a list")
        return [row for row in payload if isinstance(row, dict) and "id" in row]

    def _paged_roster(
        self, course_id: str, *, only_active: bool, fields: str, limit: int | None = None
    ) -> Iterator[dict[str, Any]]:
        """Iterate every roster row, page by page.

        Args:
            course_id: Moodle course id.
            only_active: Whether to list active enrolments only.
            fields: ``userfields`` option value.
            limit: Stop after this many rows. The caller passes the sync's enrolment cap plus one,
                so an oversize roster is detected without fetching all of it.

        Yields:
            Row dictionaries.

        Raises:
            ConnectorHttpError: If the page guard is exceeded.
        """
        offset = 0
        seen = 0
        for _ in range(self.client.max_pages):
            rows = self._roster_page(course_id, offset, only_active=only_active, fields=fields)
            yield from rows
            seen += len(rows)
            if len(rows) < ROSTER_PAGE_SIZE or (limit is not None and seen >= limit):
                return
            offset += ROSTER_PAGE_SIZE
        raise ConnectorHttpError("too_large", message="Exceeded maximum page count limit")

    def _roster(self, course_id: str) -> tuple[list[dict[str, Any]], set[str]]:
        """Return all roster rows and the ids of the active ones, fetched once per adapter.

        Args:
            course_id: Moodle course id.

        Returns:
            Tuple of full rows and the set of active user ids.

        Raises:
            ConnectorHttpError: If the id is not numeric, rows carry no ``roles`` key (the
                connector role lacks ``moodle/user:viewdetails``), or the two passes disagree.
        """
        if not course_id.isdigit():
            raise ConnectorHttpError("invalid_payload", message="Moodle course ids are numeric")
        cached = self._rosters.get(course_id)
        if cached is not None:
            return cached
        limit = int(getattr(settings, "ENGAGE_SYNC_MAX_ENROLLMENTS", 50000)) + 1
        rows = list(
            self._paged_roster(course_id, only_active=False, fields="id,roles,groups", limit=limit)
        )
        # One role-less row is normal (an enrolment without a role). A roster where no row has
        # roles means the connector role lacks moodle/user:viewdetails and would look like
        # "everyone left", so it is an error.
        if rows and not any("roles" in row for row in rows):
            raise ConnectorHttpError(
                "invalid_payload",
                message=(
                    "Roster rows carry no roles; the connector role probably lacks "
                    "moodle/user:viewdetails"
                ),
            )
        roleless = sum(1 for row in rows if "roles" not in row)
        if roleless:
            logger.info(
                "Moodle roster for course %s has %d rows without roles; they are skipped",
                course_id,
                roleless,
            )
        # The active pass is only needed for rows already fetched, so it is bounded as well.
        active = {
            str(row["id"])
            for row in self._paged_roster(course_id, only_active=True, fields="id", limit=limit)
        }
        if len(rows) < limit and not active <= {str(row["id"]) for row in rows}:
            raise ConnectorHttpError(
                "invalid_payload", message="Active roster is not a subset of the full roster"
            )
        self._rosters[course_id] = (rows, active)
        return rows, active

    def iter_enrollments(self, course_external_id: str) -> Iterator[RemoteEnrollment]:
        """Iterate over the enrolments that map to a learner or teaching-staff role.

        Args:
            course_external_id: Moodle course id.

        Yields:
            RemoteEnrollment records keyed by Moodle user id.
        """
        rows, active = self._roster(course_external_id)
        staff, learner = self._staff_roles(), self._learner_roles()
        for row in rows:
            shortnames = {
                str(r.get("shortname"))
                for r in row.get("roles", [])
                if isinstance(r, dict) and r.get("shortname")
            }
            if shortnames & staff:
                role = "teaching_staff"
            elif shortnames & learner:
                role = "learner"
            else:
                continue
            user_id = str(row["id"])
            yield RemoteEnrollment(
                member=RemoteMember(username="", external_user_id=user_id),
                role=role,  # type: ignore[arg-type]
                is_active=user_id in active,
            )

    def iter_groups(self, course_external_id: str) -> Iterator[RemoteGroup]:
        """Iterate over course groups, built from the groups listed on roster rows.

        Args:
            course_external_id: Moodle course id.

        Yields:
            RemoteGroup records of kind ``group``.
        """
        rows, _ = self._roster(course_external_id)
        names: dict[str, str] = {}
        members: dict[str, list[RemoteMember]] = {}
        for row in rows:
            for group in row.get("groups", []):
                if not isinstance(group, dict) or "id" not in group:
                    continue
                group_id = str(group["id"])
                names[group_id] = str(group.get("name") or group_id)
                members.setdefault(group_id, []).append(
                    RemoteMember(username="", external_user_id=str(row["id"]))
                )
        for group_id in sorted(names, key=int if all(g.isdigit() for g in names) else str):
            yield RemoteGroup(
                kind="group",
                external_id=group_id,
                name=names[group_id],
                members=tuple(members[group_id]),
            )

    def iter_site_groups(self) -> Iterator[RemoteSiteGroup]:
        """Iterate over every cohort, without members.

        Yields:
            RemoteSiteGroup records.

        Raises:
            ConnectorHttpError: If the page guard is exceeded or a payload is malformed.
        """
        for page in range(self.client.max_pages):
            payload = self._call(
                "core_cohort_search_cohorts",
                {
                    "query": "",
                    "context": {"contextid": 1},
                    "includes": "all",
                    "limitfrom": page,
                    "limitnum": COHORT_PAGE_SIZE,
                },
            )
            cohorts = payload.get("cohorts") if isinstance(payload, dict) else None
            if not isinstance(cohorts, list):
                raise ConnectorHttpError("invalid_payload", message="Cohort payload has no list")
            for cohort in cohorts:
                if isinstance(cohort, dict) and "id" in cohort:
                    yield RemoteSiteGroup(
                        external_id=str(cohort["id"]), name=str(cohort.get("name") or cohort["id"])
                    )
            if len(cohorts) < COHORT_PAGE_SIZE:  # limitfrom is a page index here
                return
        raise ConnectorHttpError("too_large", message="Exceeded maximum page count limit")

    def get_site_group_members(
        self, external_ids: Sequence[str]
    ) -> dict[str, tuple[RemoteMember, ...]]:
        """Fetch cohort members for the given cohort ids.

        Args:
            external_ids: Moodle cohort ids.

        Returns:
            Mapping of cohort id to members. A cohort missing from the answer is absent.

        Raises:
            ConnectorHttpError: If a payload is malformed.
        """
        result: dict[str, tuple[RemoteMember, ...]] = {}
        ids = [i for i in external_ids if i.isdigit()]
        for start in range(0, len(ids), COHORT_MEMBER_BATCH):
            batch = ids[start : start + COHORT_MEMBER_BATCH]
            payload = self._call("core_cohort_get_cohort_members", {"cohortids": batch})
            if not isinstance(payload, list):
                raise ConnectorHttpError("invalid_payload", message="Cohort members not a list")
            for entry in payload:
                if not isinstance(entry, dict) or "cohortid" not in entry:
                    continue
                user_ids = entry.get("userids", [])
                if not isinstance(user_ids, list):
                    raise ConnectorHttpError("invalid_payload", message="Cohort userids not a list")
                result[str(entry["cohortid"])] = tuple(
                    RemoteMember(username="", external_user_id=str(uid)) for uid in user_ids
                )
        return result

    def resolve_user_ids(self, usernames: Sequence[str]) -> dict[str, str]:
        """Return no mappings: roster rows already carry the Moodle user id.

        Args:
            usernames: Ignored.

        Returns:
            An empty mapping.
        """
        return {}

    def check(self) -> list[str]:
        """Verify the token, the REST protocol and the capabilities the sync relies on.

        Returns:
            Findings, empty if healthy.
        """
        findings: list[str] = []
        try:
            self._call("core_course_get_courses_by_field", {"field": "id", "value": 1})
        except ConnectorHttpError as err:
            findings.append(f"Moodle web service check failed: [{err.error_code}] {err.message}")
            return findings
        try:
            list(islice_first(self.iter_site_groups()))
        except ConnectorHttpError as err:
            findings.append(f"Cohort check failed (moodle/cohort:view?): [{err.error_code}]")
        course_id = (
            Course.objects.filter(connector=self.connector, tracked=True)
            .values_list("external_id", flat=True)
            .first()
        )
        if course_id:
            try:
                self._roster_page(course_id, 0, only_active=True, fields="id")
                rows = self._roster_page(course_id, 0, only_active=False, fields="id,roles,groups")
                if rows and not any("roles" in row for row in rows):
                    findings.append(
                        "Roster rows carry no roles: grant moodle/user:viewdetails to the "
                        "connector role."
                    )
            except ConnectorHttpError as err:
                findings.append(f"Roster check failed: [{err.error_code}] {err.message}")
        return findings


def islice_first(iterator: Iterator[RemoteSiteGroup]) -> Iterator[RemoteSiteGroup]:
    """Yield at most the first item of an iterator.

    Args:
        iterator: Source iterator.

    Yields:
        The first item, if any.
    """
    for item in iterator:
        yield item
        return


__all__ = ["MOODLE_ALLOWLIST", "MOODLE_FUNCTIONS", "MoodleConnectorAdapter"]
