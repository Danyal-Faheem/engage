"""A fake Moodle web-service site for connector tests."""

from __future__ import annotations

import io
import json
import urllib.parse
from pathlib import Path
from typing import Any

import requests

FIXTURES = Path(__file__).parent / "fixtures" / "moodle"
TOKEN = "wstoken-for-tests-0123456789"  # noqa: S105 - not a real secret


def fixture(name: str) -> Any:
    """Load a scrubbed spike sample.

    Args:
        name: File name under tests/fixtures/moodle.

    Returns:
        Decoded JSON.
    """
    return json.loads((FIXTURES / name).read_text())


def response(payload: Any = None, *, status: int = 200, raw: bytes | None = None) -> Any:
    """Build a buffered requests.Response.

    Args:
        payload: JSON body.
        status: HTTP status.
        raw: Raw body overriding payload.

    Returns:
        The response object.
    """
    body = raw if raw is not None else json.dumps(payload).encode()
    resp = requests.Response()
    resp.status_code = status
    resp.headers = requests.structures.CaseInsensitiveDict({"Content-Type": "application/json"})
    resp._content = body
    resp.raw = io.BytesIO(body)
    return resp


def unflatten_options(form: dict[str, str]) -> dict[str, str]:
    """Collapse ``options[i][name]``/``options[i][value]`` pairs into a dict.

    Args:
        form: Flat POST fields.

    Returns:
        Mapping of option name to value.
    """
    names: dict[str, str] = {}
    values: dict[str, str] = {}
    for key, value in form.items():
        if key.startswith("options[") and key.endswith("][name]"):
            names[key[len("options[") : -len("][name]")]] = value
        elif key.startswith("options[") and key.endswith("][value]"):
            values[key[len("options[") : -len("][value]")]] = value
    return {name: values[idx] for idx, name in names.items()}


class FakeMoodle:
    """A requests.Session stand-in that behaves like a Moodle web-service endpoint."""

    def __init__(self) -> None:
        self.courses: list[dict[str, Any]] = [
            {"id": 1, "fullname": "Site", "shortname": "site", "startdate": 0, "enddate": 0},
            {
                "id": 2,
                "fullname": "Spike Course 101",
                "shortname": "SPK101",
                "startdate": 1_700_000_000,
                "enddate": 0,
            },
        ]
        self.rosters: dict[str, list[dict[str, Any]]] = {}
        self.suspended: dict[str, set[int]] = {}
        self.cohorts: list[dict[str, Any]] = []
        self.cohort_members: dict[int, list[int]] = {}
        self.cohorts_unanswered: set[int] = set()  # omitted from the members answer
        self.calls: list[dict[str, Any]] = []
        self.urls: list[str] = []
        self.error: dict[str, Any] | None = None
        self.status: int = 200
        self.raw_body: bytes | None = None

    def close(self) -> None:
        """Match the Session API."""

    def request(self, **kwargs: Any) -> Any:
        """Serve one web-service call.

        Args:
            **kwargs: The arguments requests.Session.request would receive.

        Returns:
            A buffered response.
        """
        self.urls.append(kwargs["url"])
        form: dict[str, str] = dict(kwargs.get("data") or {})
        self.calls.append(form)
        if self.raw_body is not None or self.status != 200:
            return response(
                raw=self.raw_body if self.raw_body is not None else b"", status=self.status
            )
        if self.error is not None:
            return response(self.error)
        function = form.get("wsfunction", "")
        if form.get("wstoken") != TOKEN:
            return response(
                {"exception": "moodle_exception", "errorcode": "invalidtoken", "message": "x"}
            )
        handler = getattr(self, f"fn_{function}", None)
        if handler is None:
            return response(
                {"exception": "webservice_access_exception", "errorcode": "accessexception"}
            )
        return response(handler(form))

    def fn_core_course_get_courses_by_field(self, form: dict[str, str]) -> Any:
        """Serve courses, optionally filtered by id."""
        if form.get("field") == "id":
            rows = [c for c in self.courses if str(c["id"]) == form.get("value")]
        else:
            rows = self.courses
        return {"courses": rows, "warnings": []}

    def fn_core_enrol_get_enrolled_users(self, form: dict[str, str]) -> Any:
        """Serve one roster page, honouring onlyactive, limitfrom and limitnumber."""
        options = unflatten_options(form)
        rows = list(self.rosters.get(form["courseid"], []))
        if options.get("onlyactive") == "1":
            gone = self.suspended.get(form["courseid"], set())
            rows = [r for r in rows if r["id"] not in gone]
        start = int(options.get("limitfrom", "0"))
        size = int(options.get("limitnumber", "0")) or len(rows)
        return rows[start : start + size]

    def fn_core_cohort_search_cohorts(self, form: dict[str, str]) -> Any:
        """Serve one cohort page; limitfrom is a PAGE index."""
        page = int(form.get("limitfrom", "0"))
        size = int(form.get("limitnum", "25"))
        return {"cohorts": self.cohorts[page * size : (page + 1) * size]}

    def fn_core_cohort_get_cohort_members(self, form: dict[str, str]) -> Any:
        """Serve members of the requested cohorts."""
        ids = [int(v) for k, v in form.items() if k.startswith("cohortids[")]
        return [
            {"cohortid": i, "userids": self.cohort_members.get(i, [])}
            for i in ids
            if i not in self.cohorts_unanswered
        ]


def student(user_id: int, *groups: tuple[int, str]) -> dict[str, Any]:
    """Build a roster row for a student.

    Args:
        user_id: Moodle user id.
        *groups: (id, name) pairs.

    Returns:
        A row shaped like the spike sample.
    """
    row: dict[str, Any] = {
        "id": user_id,
        "fullname": "<redacted>",
        "roles": [{"roleid": 5, "name": "", "shortname": "student", "sortorder": 0}],
    }
    if groups:
        row["groups"] = [
            {"id": gid, "name": name, "description": "", "descriptionformat": 1}
            for gid, name in groups
        ]
    return row


def teacher(user_id: int, shortname: str = "editingteacher") -> dict[str, Any]:
    """Build a roster row for a teacher.

    Args:
        user_id: Moodle user id.
        shortname: Role shortname.

    Returns:
        A row shaped like the spike sample.
    """
    return {
        "id": user_id,
        "fullname": "<redacted>",
        "roles": [{"roleid": 3, "name": "", "shortname": shortname, "sortorder": 0}],
    }


def form_of(url_data: str) -> dict[str, str]:
    """Parse a urlencoded body.

    Args:
        url_data: Encoded form.

    Returns:
        Flat mapping.
    """
    return dict(urllib.parse.parse_qsl(url_data))


def make_adapter(connector: Any, site: FakeMoodle) -> Any:
    """Build a Moodle adapter over a fake site, without retries.

    Args:
        connector: Moodle Connector.
        site: Fake site serving the web-service calls.

    Returns:
        A MoodleConnectorAdapter whose HTTP client talks to the fake.
    """
    from engage.connectors.adapters.moodle import MOODLE_ALLOWLIST, MoodleConnectorAdapter
    from engage.connectors.http import ConnectorHttpClient

    client = ConnectorHttpClient(
        connector=connector,
        allowlist=MOODLE_ALLOWLIST,
        session=site,  # type: ignore[arg-type]
        max_attempts=1,
    )
    return MoodleConnectorAdapter(connector, client=client)
