"""Fake Canvas OAuth2 and REST API v1 views for testing and Playwright E2E automation.

Mirrors the endpoints consumed by ``CanvasOAuthAdapter`` and ``CanvasConnectorAdapter``:
- ``/login/oauth2/auth`` and ``/login/oauth2/token``
- ``/api/v1/users/self/profile``
- ``/api/v1/accounts/<account_id>/courses`` (with ``Link: rel="next"`` pagination)
- ``/api/v1/courses/<course_id>``
- ``/api/v1/courses/<course_id>/sections``
- ``/api/v1/courses/<course_id>/enrollments`` (including ``ObserverEnrollment`` records)

Enabled only when ``ENGAGE_TEST_FAKE_CANVAS=1`` and ``DJANGO_DEBUG=1``.
"""

from __future__ import annotations

import json
import os
import secrets
import tempfile
from datetime import UTC, timedelta
from functools import wraps
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

OAUTH_CLIENT_ID = "fake-canvas-oauth-client"
OAUTH_CLIENT_SECRET = "fake-canvas-oauth-secret"
API_TOKEN = "fake-canvas-api-token"

COURSES_MAX_PER_PAGE = 2
ENROLLMENTS_MAX_PER_PAGE = 3
SECTIONS_MAX_PER_PAGE = 2

USER_PROFILES: dict[str, dict[str, Any]] = {
    "learner": {
        "id": 2001,
        "global_id": "20010000000000001",
        "login_id": "canvas.learner",
        "name": "Clara Canvas",
        "primary_email": "canvas.learner@campus.edu",
    },
    "instructor": {
        "id": 2002,
        "global_id": "20010000000000002",
        "login_id": "canvas.instructor",
        "name": "Ian Instructor",
        "primary_email": "canvas.instructor@campus.edu",
    },
    "ta": {
        "id": 2003,
        "global_id": "20010000000000003",
        "login_id": "canvas.ta",
        "name": "Tessa TA",
        "primary_email": "canvas.ta@campus.edu",
    },
    "designer": {
        "id": 2004,
        "global_id": "20010000000000004",
        "login_id": "canvas.designer",
        "name": "Devon Designer",
        "primary_email": "canvas.designer@campus.edu",
    },
    "observer": {
        "id": 2005,
        "global_id": "20010000000000005",
        "login_id": "canvas.observer",
        "name": "Owen Observer",
        "primary_email": "canvas.observer@campus.edu",
    },
    "student2": {
        "id": 2006,
        "global_id": "20010000000000006",
        "login_id": "canvas.student2",
        "name": "Sam Student",
        "primary_email": "canvas.student2@campus.edu",
    },
}

# Dates are days from today, so the courses never pass the sync's archive window. A course without
# its own dates uses its term's. _dated turns them into timestamps when a course is requested.
_TERM_FALL_2026: dict[str, Any] = {
    "id": 1,
    "name": "Fall 2026",
    "start_at": -37,
    "end_at": 125,
}

COURSES: tuple[dict[str, Any], ...] = (
    {
        "id": 101,
        "name": "Canvas Foundations",
        "course_code": "CANV-101",
        "workflow_state": "available",
        "start_at": -30,
        "end_at": 120,
        "term": _TERM_FALL_2026,
        "total_students": 2,
    },
    {
        "id": 102,
        "name": "Canvas Seminar",
        "course_code": "CANV-202",
        "workflow_state": "available",
        "start_at": None,
        "end_at": None,
        "term": _TERM_FALL_2026,
        "total_students": 1,
    },
    {
        "id": 103,
        "name": "Archived Canvas Sandbox",
        "course_code": "CANV-999",
        "workflow_state": "deleted",
        "start_at": -600,
        "end_at": -480,
        "term": _TERM_FALL_2026,
        "total_students": 0,
    },
)

SECTIONS_BY_COURSE: dict[str, tuple[dict[str, Any], ...]] = {
    "101": (
        {"id": 501, "name": "Section A", "course_id": 101},
        {"id": 502, "name": "Section B", "course_id": 101},
    ),
    "102": ({"id": 503, "name": "Seminar Section", "course_id": 102},),
    "103": (),
}

ENROLLMENTS_BY_COURSE: dict[str, tuple[dict[str, Any], ...]] = {
    "101": (
        {
            "id": 9001,
            "type": "TeacherEnrollment",
            "user_id": USER_PROFILES["instructor"]["id"],
            "course_id": 101,
            "course_section_id": 501,
            "enrollment_state": "active",
            "workflow_state": "active",
            "user": {
                "id": USER_PROFILES["instructor"]["id"],
                "name": USER_PROFILES["instructor"]["name"],
                "login_id": USER_PROFILES["instructor"]["login_id"],
            },
        },
        {
            "id": 9002,
            "type": "TaEnrollment",
            "user_id": USER_PROFILES["ta"]["id"],
            "course_id": 101,
            "course_section_id": 501,
            "enrollment_state": "active",
            "workflow_state": "active",
            "user": {
                "id": USER_PROFILES["ta"]["id"],
                "name": USER_PROFILES["ta"]["name"],
                "login_id": USER_PROFILES["ta"]["login_id"],
            },
        },
        {
            "id": 9003,
            "type": "DesignerEnrollment",
            "user_id": USER_PROFILES["designer"]["id"],
            "course_id": 101,
            "course_section_id": 502,
            "enrollment_state": "active",
            "workflow_state": "active",
            "user": {
                "id": USER_PROFILES["designer"]["id"],
                "name": USER_PROFILES["designer"]["name"],
                "login_id": USER_PROFILES["designer"]["login_id"],
            },
        },
        {
            "id": 9004,
            "type": "StudentEnrollment",
            "user_id": USER_PROFILES["learner"]["id"],
            "course_id": 101,
            "course_section_id": 501,
            "enrollment_state": "active",
            "workflow_state": "active",
            "user": {
                "id": USER_PROFILES["learner"]["id"],
                "name": USER_PROFILES["learner"]["name"],
                "login_id": USER_PROFILES["learner"]["login_id"],
            },
        },
        {
            "id": 9005,
            "type": "StudentEnrollment",
            "user_id": USER_PROFILES["student2"]["id"],
            "course_id": 101,
            "course_section_id": 502,
            "enrollment_state": "active",
            "workflow_state": "active",
            "user": {
                "id": USER_PROFILES["student2"]["id"],
                "name": USER_PROFILES["student2"]["name"],
                "login_id": USER_PROFILES["student2"]["login_id"],
            },
        },
        {
            "id": 9006,
            "type": "ObserverEnrollment",
            "user_id": USER_PROFILES["observer"]["id"],
            "course_id": 101,
            "course_section_id": 501,
            "enrollment_state": "active",
            "workflow_state": "active",
            "user": {
                "id": USER_PROFILES["observer"]["id"],
                "name": USER_PROFILES["observer"]["name"],
                "login_id": USER_PROFILES["observer"]["login_id"],
            },
        },
    ),
    "102": (
        {
            "id": 9011,
            "type": "TeacherEnrollment",
            "user_id": USER_PROFILES["instructor"]["id"],
            "course_id": 102,
            "course_section_id": 503,
            "enrollment_state": "active",
            "workflow_state": "active",
            "user": {
                "id": USER_PROFILES["instructor"]["id"],
                "name": USER_PROFILES["instructor"]["name"],
                "login_id": USER_PROFILES["instructor"]["login_id"],
            },
        },
        {
            "id": 9012,
            "type": "StudentEnrollment",
            "user_id": USER_PROFILES["learner"]["id"],
            "course_id": 102,
            "course_section_id": 503,
            "enrollment_state": "active",
            "workflow_state": "active",
            "user": {
                "id": USER_PROFILES["learner"]["id"],
                "name": USER_PROFILES["learner"]["name"],
                "login_id": USER_PROFILES["learner"]["login_id"],
            },
        },
    ),
    "103": (),
}

ENROLLMENT_ROLE_TYPES: dict[str, str] = {
    "teacher": "TeacherEnrollment",
    "ta": "TaEnrollment",
    "designer": "DesignerEnrollment",
    "student": "StudentEnrollment",
    "observer": "ObserverEnrollment",
}
ENROLLMENT_CHANGES_FILE_NAME = "canvas_enrollment_changes.json"
ADDED_ENROLLMENT_ID_BASE = 19000


def _changes_path() -> Path:
    """Return the file that records the enrolment changes made by the test commands.

    The path is computed on each call, so a test can point ``BASE_DIR`` at a temporary directory.

    Returns:
        ``<BASE_DIR>/fake_canvas/canvas_enrollment_changes.json``.
    """
    return Path(settings.BASE_DIR) / "fake_canvas" / ENROLLMENT_CHANGES_FILE_NAME


def _read_changes() -> dict[str, list[dict[str, Any]]]:
    """Return the recorded enrolment changes. A missing file means there are none.

    Returns:
        ``{"added": [enrolment row, ...], "removed": [{"course_id", "user_id"}, ...]}``. A
        ``removed`` entry hides the fixture enrolment of that user in that course.
    """
    try:
        raw = _changes_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"added": [], "removed": []}
    data: dict[str, list[dict[str, Any]]] = json.loads(raw)
    return data


def _write_changes(changes: dict[str, list[dict[str, Any]]]) -> None:
    """Replace the changes file atomically, so a request never reads a partial file.

    Args:
        changes: The complete set of recorded changes.
    """
    path = _changes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{ENROLLMENT_CHANGES_FILE_NAME}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(changes, handle)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _check_course_and_user(course_id: str, user_id: int) -> None:
    """Check that a course and a user are fixture values.

    Args:
        course_id: Canvas course ID.
        user_id: Canvas user ID.

    Raises:
        ValueError: If the course or the user is not in the fixtures.
    """
    if course_id not in ENROLLMENTS_BY_COURSE:
        raise ValueError(f"Unknown fake Canvas course: {course_id!r}.")
    if not any(profile["id"] == user_id for profile in USER_PROFILES.values()):
        raise ValueError(f"Unknown fake Canvas user ID: {user_id}.")


def _record_removal(changes: dict[str, list[dict[str, Any]]], course_id: str, user_id: int) -> None:
    """Hide the user's fixture enrolment in the course and drop any enrolment added there.

    Args:
        changes: Changes to update in place.
        course_id: Canvas course ID, already checked against the fixtures.
        user_id: Canvas user ID, already checked against the fixtures.
    """
    key = {"course_id": int(course_id), "user_id": user_id}
    if key not in changes["removed"]:
        changes["removed"].append(key)
    changes["added"] = [
        row
        for row in changes["added"]
        if (row["course_id"], row["user_id"]) != (int(course_id), user_id)
    ]


def enrol_user(
    course_id: str, user_id: int, role: str = "student", section_id: int | None = None
) -> None:
    """Enrol a fixture user in a fixture course, replacing any enrolment they hold there.

    Args:
        course_id: Canvas course ID of a fixture course.
        user_id: Canvas user ID of a fixture profile.
        role: Enrolment role key from ``ENROLLMENT_ROLE_TYPES``.
        section_id: Section to enrol into. Defaults to the course's first section.

    Raises:
        ValueError: If the course, user, role or section is not a fixture value.
    """
    _check_course_and_user(course_id, user_id)
    if role not in ENROLLMENT_ROLE_TYPES:
        raise ValueError(f"Unknown enrolment role: {role!r}.")
    sections = SECTIONS_BY_COURSE[course_id]
    if section_id is None:
        section_id = sections[0]["id"] if sections else None
    elif section_id not in {section["id"] for section in sections}:
        raise ValueError(f"Section {section_id} is not in course {course_id}.")
    profile = next(p for p in USER_PROFILES.values() if p["id"] == user_id)

    changes = _read_changes()
    _record_removal(changes, course_id, user_id)
    next_id = max((row["id"] for row in changes["added"]), default=ADDED_ENROLLMENT_ID_BASE) + 1
    changes["added"].append(
        {
            "id": next_id,
            "type": ENROLLMENT_ROLE_TYPES[role],
            "user_id": user_id,
            "course_id": int(course_id),
            "course_section_id": section_id,
            "enrollment_state": "active",
            "workflow_state": "active",
            "user": {
                "id": profile["id"],
                "name": profile["name"],
                "login_id": profile["login_id"],
            },
        }
    )
    _write_changes(changes)


def unenrol_user(course_id: str, user_id: int) -> None:
    """Remove a fixture user's enrolment in a fixture course. Doing it twice changes nothing more.

    Args:
        course_id: Canvas course ID of a fixture course.
        user_id: Canvas user ID of a fixture profile.

    Raises:
        ValueError: If the course or the user is not a fixture value.
    """
    _check_course_and_user(course_id, user_id)
    changes = _read_changes()
    _record_removal(changes, course_id, user_id)
    _write_changes(changes)


def course_enrollment_rows(course_id: str) -> list[dict[str, Any]] | None:
    """Return a course's enrolments with the recorded changes applied.

    Args:
        course_id: Canvas course ID.

    Returns:
        The enrolment rows, or None when the course is not a fixture course.
    """
    fixtures = ENROLLMENTS_BY_COURSE.get(course_id)
    if fixtures is None:
        return None
    changes = _read_changes()
    suppressed = {(item["course_id"], item["user_id"]) for item in changes["removed"]}
    rows = [row for row in fixtures if (row["course_id"], row["user_id"]) not in suppressed]
    return rows + [row for row in changes["added"] if str(row["course_id"]) == course_id]


AUTHORIZE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Fake Canvas OAuth Authorization</title>
  <style>
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #f8fafc;
      display: flex;
      align-items: center;
      justify-content: center;
      min-height: 100vh;
      margin: 0;
    }}
    .card {{
      background: white;
      border-radius: 12px;
      padding: 32px;
      box-shadow: 0 4px 12px rgba(0, 0, 0, 0.08);
      max-width: 400px;
      width: 100%;
      text-align: center;
    }}
    h1 {{
      font-size: 20px;
      font-weight: 700;
      margin-bottom: 8px;
      color: #0f172a;
    }}
    p {{
      font-size: 13px;
      color: #64748b;
      margin-bottom: 24px;
    }}
    .btn {{
      display: block;
      width: 100%;
      padding: 12px;
      margin-bottom: 12px;
      border: none;
      border-radius: 6px;
      font-size: 14px;
      font-weight: 600;
      cursor: pointer;
    }}
    .btn-learner {{ background: #2b7abc; color: white; }}
    .btn-instructor {{ background: #0d9488; color: white; }}
    .btn-observer {{ background: #475569; color: white; }}
    .btn-deny {{ background: #b3261e; color: white; }}
  </style>
</head>
<body>
  <main class="card">
    <h1>Sign In with Campus Canvas</h1>
    <p>Select a Canvas persona or deny authorization to continue.</p>
    <form method="POST" action="">
      <input type="hidden" name="redirect_uri" value="{redirect_uri}">
      <input type="hidden" name="state" value="{state}">
      <input type="hidden" name="client_id" value="{client_id}">

      <button type="submit" name="user" value="learner" class="btn btn-learner">
        Sign In as Canvas Learner
      </button>
      <button type="submit" name="user" value="instructor" class="btn btn-instructor">
        Sign In as Canvas Instructor
      </button>
      <button type="submit" name="user" value="observer" class="btn btn-observer">
        Sign In as Canvas Observer
      </button>
      <button type="submit" name="error" value="access_denied" class="btn btn-deny">
        Deny Authorization
      </button>
    </form>
  </main>
</body>
</html>"""


def _append_query_params(url: str, params: dict[str, str]) -> str:
    """Append query parameters to an existing URL.

    Args:
        url: Destination URL.
        params: Query parameters to set or overwrite.

    Returns:
        Updated URL string.
    """
    parsed = urlparse(url)
    existing_params = dict(parse_qsl(parsed.query))
    existing_params.update(params)
    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            urlencode(existing_params),
            parsed.fragment,
        )
    )


def _configured_api_token() -> str:
    """Return the expected static Bearer token for fake Canvas REST endpoints.

    Returns:
        The configured test Bearer token string.
    """
    return (
        getattr(settings, "FAKE_CANVAS_API_TOKEN", "")
        or os.environ.get("FAKE_CANVAS_API_TOKEN", "")
        or API_TOKEN
    )


def _configured_oauth_secret() -> str:
    """Return the expected OAuth2 client secret for fake Canvas token exchange.

    Returns:
        The configured OAuth2 client secret string.
    """
    return (
        getattr(settings, "FAKE_CANVAS_OAUTH_SECRET", "")
        or os.environ.get("FAKE_CANVAS_OAUTH_SECRET", "")
        or OAUTH_CLIENT_SECRET
    )


def _canvas_error(status: int, message: str) -> JsonResponse:
    """Build a Canvas-shaped JSON error response.

    Args:
        status: HTTP status code.
        message: Error detail message.

    Returns:
        JsonResponse matching Canvas error shape.
    """
    return JsonResponse({"errors": [{"message": message}]}, status=status)


def _valid_api_bearer(request: HttpRequest) -> bool:
    """Check whether the request carries the expected static Canvas API Bearer token.

    Args:
        request: Incoming HTTP request.

    Returns:
        True when the Bearer token matches in constant time.
    """
    header: str = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, token = header.partition(" ")
    if scheme != "Bearer":
        return False
    expected = _configured_api_token()
    return bool(token) and secrets.compare_digest(token.strip().encode(), expected.encode())


def _require_api_token(view_func: Any) -> Any:
    """Require a valid static Canvas API Bearer token on a REST view.

    Args:
        view_func: Wrapped Django view callable.

    Returns:
        Wrapped view enforcing Bearer authentication.
    """

    @wraps(view_func)
    def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not _valid_api_bearer(request):
            return _canvas_error(401, "Invalid access token.")
        return view_func(request, *args, **kwargs)

    return wrapped


def _oauth_persona_from_request(request: HttpRequest) -> dict[str, Any] | None:
    """Resolve a user profile from a fake Canvas OAuth Bearer access token.

    Args:
        request: Incoming HTTP request.

    Returns:
        Matching profile dictionary, or None when unauthorized.
    """
    header: str = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, token = header.partition(" ")
    if scheme != "Bearer":
        return None
    token = token.strip()
    for persona, profile in USER_PROFILES.items():
        expected = f"canvas-oauth-{persona}"
        if secrets.compare_digest(token.encode(), expected.encode()):
            return profile
    return None


def _parse_positive_int(raw: str | None, default: int) -> int | None:
    """Parse a positive integer query parameter.

    Args:
        raw: Raw string parameter value, or None.
        default: Value returned when ``raw`` is None or blank.

    Returns:
        Parsed positive integer, or None when invalid.
    """
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 1 else None


def _paginated_response(
    request: HttpRequest,
    items: list[dict[str, Any]],
    *,
    max_per_page: int,
) -> JsonResponse:
    """Slice ``items`` by ``page``/``per_page`` and attach RFC 5988 ``Link: rel="next"`` headers.

    Args:
        request: Incoming HTTP GET request.
        items: Full list of resource dicts to paginate.
        max_per_page: Maximum page size returned per request so multi-page Link pagination runs.

    Returns:
        JsonResponse with paginated items and optional ``Link`` header.
    """
    page = _parse_positive_int(request.GET.get("page"), 1)
    requested_per_page = _parse_positive_int(request.GET.get("per_page"), max_per_page)
    if page is None or requested_per_page is None:
        return _canvas_error(400, "Invalid pagination parameters.")

    per_page = min(requested_per_page, max_per_page)
    start = (page - 1) * per_page
    end = start + per_page
    page_items = items[start:end]

    response = JsonResponse(page_items, safe=False)
    if end < len(items):
        query_items: list[tuple[str, str]] = [
            (key, value)
            for key, values in request.GET.lists()
            if key not in {"page", "per_page"}
            for value in values
        ]
        query_items.extend([("page", str(page + 1)), ("per_page", str(per_page))])
        next_url = f"{request.build_absolute_uri(request.path)}?{urlencode(query_items)}"
        response["Link"] = f'<{next_url}>; rel="next"'
    return response


def _dated(row: dict[str, Any]) -> dict[str, str | None]:
    """Return a course's or term's dates as Canvas timestamps, counted from today.

    Args:
        row: Course or term fixture, whose dates are days from today or None.

    Returns:
        The ``start_at`` and ``end_at`` values, at midnight UTC.
    """
    today = timezone.now().astimezone(UTC).date()
    return {
        key: None if row[key] is None else f"{today + timedelta(days=row[key])}T00:00:00Z"
        for key in ("start_at", "end_at")
    }


def _serialize_course(course: dict[str, Any], includes: set[str]) -> dict[str, Any]:
    """Serialize a Canvas course dictionary respecting ``include[]`` parameters.

    Args:
        course: Source course record.
        includes: Requested ``include[]`` field names.

    Returns:
        Serialized course payload.
    """
    payload: dict[str, Any] = {
        "id": course["id"],
        "name": course["name"],
        "course_code": course["course_code"],
        "workflow_state": course["workflow_state"],
        **_dated(course),
    }
    if "term" in includes:
        payload["term"] = course["term"] | _dated(course["term"])
    if "total_students" in includes:
        payload["total_students"] = course["total_students"]
    return payload


def _is_valid_redirect_uri(value: str) -> bool:
    """Validate that an OAuth ``redirect_uri`` is an http(s) URL or single-slash relative path.

    Args:
        value: Raw ``redirect_uri`` string.

    Returns:
        True when safe to pass to ``redirect()``.
    """
    if not value or any(ord(ch) <= 0x20 or ord(ch) == 0x7F or ch == "\\" for ch in value):
        return False
    if value.startswith("/"):
        return not value.startswith("//")
    parsed = urlparse(value)
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


@csrf_exempt
@require_http_methods(["GET", "POST"])
def oauth_authorize_view(request: HttpRequest) -> HttpResponse:
    """Handle Canvas OAuth2 authorization requests.

    Supports deterministic ``user``, ``auto_approve``, or ``error`` parameters, or renders an
    interactive persona picker matching the fake OAuth UX.

    Args:
        request: Incoming HTTP GET or POST request.

    Returns:
        Redirect to ``redirect_uri`` or HTML persona selection page.
    """
    data = request.POST if request.method == "POST" else request.GET
    client_id = data.get("client_id", "")
    redirect_uri = data.get("redirect_uri", "").strip()
    state = data.get("state", "")
    user = data.get("user", "").strip()
    error = data.get("error", "").strip()
    auto_approve = data.get("auto_approve", "").strip().lower() in {"1", "true", "yes"}

    if not redirect_uri:
        return JsonResponse(
            {"error": "invalid_request", "detail": "Missing redirect_uri"},
            status=400,
        )
    if not _is_valid_redirect_uri(redirect_uri):
        return JsonResponse(
            {"error": "invalid_request", "detail": "Invalid redirect_uri"},
            status=400,
        )

    if error:
        return redirect(_append_query_params(redirect_uri, {"error": error, "state": state}))

    if user or auto_approve:
        code = user or "learner"
        return redirect(_append_query_params(redirect_uri, {"code": code, "state": state}))

    html = AUTHORIZE_HTML.format(
        redirect_uri=escape(redirect_uri),
        state=escape(state),
        client_id=escape(client_id),
    )
    return HttpResponse(html, content_type="text/html; charset=utf-8")


@csrf_exempt
@require_http_methods(["POST"])
def oauth_token_view(request: HttpRequest) -> JsonResponse:
    """Exchange a fake Canvas authorization code for an access token and user summary.

    Args:
        request: Incoming HTTP POST form request.

    Returns:
        JsonResponse containing ``access_token`` and ``user`` metadata, or error status.
    """
    grant_type = request.POST.get("grant_type", "authorization_code").strip()
    if grant_type != "authorization_code":
        return JsonResponse({"error": "unsupported_grant_type"}, status=400)

    client_id = request.POST.get("client_id", "").strip()
    client_secret = request.POST.get("client_secret", "").strip()
    expected_secret = _configured_oauth_secret()
    if (
        not client_id
        or not client_secret
        or not secrets.compare_digest(client_id.encode(), OAUTH_CLIENT_ID.encode())
        or not secrets.compare_digest(client_secret.encode(), expected_secret.encode())
    ):
        return JsonResponse({"error": "invalid_client"}, status=401)

    code = request.POST.get("code", "").strip()
    profile = USER_PROFILES.get(code)
    if profile is None:
        return JsonResponse({"error": "invalid_grant"}, status=400)

    return JsonResponse(
        {
            "access_token": f"canvas-oauth-{code}",
            "token_type": "Bearer",
            "expires_in": 3600,
            "user": {
                "id": profile["id"],
                "name": profile["name"],
                "global_id": profile["global_id"],
            },
        }
    )


@require_GET
def user_profile_view(request: HttpRequest) -> JsonResponse:
    """Return the authenticated Canvas user's profile.

    Args:
        request: Incoming HTTP GET request with OAuth Bearer token.

    Returns:
        JsonResponse with ``id``, ``name``, ``primary_email``, and ``login_id``.
    """
    profile = _oauth_persona_from_request(request)
    if profile is None:
        return _canvas_error(401, "Invalid access token.")
    return JsonResponse(
        {
            "id": profile["id"],
            "name": profile["name"],
            "primary_email": profile["primary_email"],
            "login_id": profile["login_id"],
        }
    )


@require_GET
@_require_api_token
def account_courses_view(request: HttpRequest, account_id: str) -> JsonResponse:
    """List courses for a Canvas account with filtering, includes, and Link pagination.

    Args:
        request: Incoming HTTP GET request.
        account_id: Canvas account identifier (``self`` or ``1``).

    Returns:
        Paginated JsonResponse of course objects.
    """
    if account_id not in {"self", "1"}:
        return _canvas_error(404, "The specified resource does not exist.")

    includes = set(request.GET.getlist("include[]")) | set(request.GET.getlist("include"))
    raw_types = request.GET.getlist("enrollment_type[]") or request.GET.getlist("enrollment_type")
    mapped_types = {
        ENROLLMENT_ROLE_TYPES.get(item.strip().lower(), item.strip())
        for item in raw_types
        if item.strip()
    }

    filtered: list[dict[str, Any]] = []
    for course in COURSES:
        if mapped_types:
            enrollments = ENROLLMENTS_BY_COURSE.get(str(course["id"]), ())
            if not any(row["type"] in mapped_types for row in enrollments):
                continue
        filtered.append(_serialize_course(course, includes))

    return _paginated_response(request, filtered, max_per_page=COURSES_MAX_PER_PAGE)


@require_GET
@_require_api_token
def course_detail_view(request: HttpRequest, course_id: str) -> JsonResponse:
    """Return metadata for a single Canvas course.

    Args:
        request: Incoming HTTP GET request.
        course_id: Canvas course identifier.

    Returns:
        JsonResponse with course details, or 404 when unknown.
    """
    includes = set(request.GET.getlist("include[]")) | set(request.GET.getlist("include"))
    for course in COURSES:
        if str(course["id"]) == course_id:
            return JsonResponse(_serialize_course(course, includes))
    return _canvas_error(404, "The specified resource does not exist.")


@require_GET
@_require_api_token
def course_sections_view(request: HttpRequest, course_id: str) -> JsonResponse:
    """List sections for a Canvas course with Link pagination.

    Args:
        request: Incoming HTTP GET request.
        course_id: Canvas course identifier.

    Returns:
        Paginated JsonResponse of section objects, or 404 when unknown.
    """
    sections = SECTIONS_BY_COURSE.get(course_id)
    if sections is None:
        return _canvas_error(404, "The specified resource does not exist.")
    return _paginated_response(request, list(sections), max_per_page=SECTIONS_MAX_PER_PAGE)


@require_GET
@_require_api_token
def course_enrollments_view(request: HttpRequest, course_id: str) -> JsonResponse:
    """List enrollments for a Canvas course with Link pagination.

    Args:
        request: Incoming HTTP GET request.
        course_id: Canvas course identifier.

    Returns:
        Paginated JsonResponse of enrollment objects, or 404 when unknown.
    """
    enrollments = course_enrollment_rows(course_id)
    if enrollments is None:
        return _canvas_error(404, "The specified resource does not exist.")
    return _paginated_response(request, enrollments, max_per_page=ENROLLMENTS_MAX_PER_PAGE)
