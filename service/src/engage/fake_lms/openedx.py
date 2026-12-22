"""Test-only Open edX REST surface that the demo connector syncs from.

The connector adapter in ``engage.connectors.adapters.openedx`` reads these endpoints during a
sync. This module serves the same JSON shapes for the one demo course, so ``engage_sync`` really
syncs a roster without a live LMS. The roster is fixed, apart from members removed with
``remove_member``. Removals live in a JSON file that every request reads, so the server and a
separate sync process see the same state.

Enabled only with ENGAGE_TEST_FAKE_LMS=1 and DJANGO_DEBUG=1, like the rest of ``engage.fake_lms``.
"""

from __future__ import annotations

import base64
import functools
import json
import os
import secrets
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import re_path
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from .signing import COURSE_KEY

CONNECTOR_CLIENT_ID = "engage-demo-connector"
CONNECTOR_CLIENT_SECRET = "fake-connector-secret"
ACCESS_TOKEN = "fake-access-token"
# The JWT the token endpoint issues for token_type=jwt. Distinct from the opaque token, so a
# request that sends one under the other scheme is refused.
JWT_ACCESS_TOKEN = "fake-jwt-access-token"
TOKEN_EXPIRES_IN_SECONDS = 3600
COURSE_ID = COURSE_KEY
COURSE_NAME = "Intro to Robotics"
COURSE_NUMBER = "ROBO101"
COHORT_ID = 1
COHORT_NAME = "Cohort A"
ROSTER_FILE_NAME = "openedx_roster.json"
# Open edX numeric user id of each fake account, keyed by username.
ACCOUNT_IDS: dict[str, int] = {
    "learner": 1,
    "officer": 2,
    "admin": 3,
    "instructor": 4,
    "peer-1": 11,
    "peer-2": 12,
    "peer-3": 13,
    "peer-4": 14,
}
# Enrolled and active in the course. The instructor is enrolled and also listed in the
# instructor role through ROLE_MEMBERS.
ENROLLED_USERNAMES: tuple[str, ...] = (
    "learner",
    "instructor",
    "peer-1",
    "peer-2",
    "peer-3",
    "peer-4",
)
# Members of each course role. The instructor is enrolled, so the sync merges them into the
# roster. The officer holds the staff role without enrolling, as course staff often do, so the
# sync adds them from the roster alone. Both paths reach course-space officer membership.
ROLE_MEMBERS: dict[str, tuple[str, ...]] = {"instructor": ("instructor",), "staff": ("officer",)}
# What the LMS returns for each role member. The adapter drops the emails and names, so the
# fake sends them too, which keeps that data minimisation under test.
ROLE_MEMBER_PROFILES: dict[str, dict[str, str]] = {
    "instructor": {
        "email": "instructor@campus.edu",
        "first_name": "Riley",
        "last_name": "Instructor",
    },
    "officer": {"email": "officer@campus.edu", "first_name": "Alex", "last_name": "Officer"},
}
COHORT_USERNAMES: tuple[str, ...] = ("learner", "peer-1", "peer-2", "peer-3", "peer-4")


def _roster_path() -> Path:
    """Return the file that records the removed members.

    The path is computed on each call, so a test can point ``BASE_DIR`` at a temporary directory.

    Returns:
        ``<BASE_DIR>/fake_lms/openedx_roster.json``.
    """
    return Path(settings.BASE_DIR) / "fake_lms" / ROSTER_FILE_NAME


def removed_usernames() -> set[str]:
    """Return the usernames that were removed from the fake roster.

    A missing file means nothing is removed.

    Returns:
        The removed usernames.

    Raises:
        ValueError: If the roster file does not hold a ``removed`` list of usernames.
    """
    try:
        raw = _roster_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    data = json.loads(raw)
    removed = data.get("removed") if isinstance(data, dict) else None
    if not isinstance(removed, list) or not all(isinstance(name, str) for name in removed):
        raise ValueError(f"{ROSTER_FILE_NAME} must hold a 'removed' list of usernames.")
    return set(removed)


def _write_roster(removed: set[str]) -> None:
    """Replace the roster file atomically, so a reader never sees a partial file.

    Args:
        removed: The complete set of removed usernames to store.
    """
    path = _roster_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{ROSTER_FILE_NAME}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"removed": sorted(removed)}, handle)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _require_known(username: str) -> None:
    """Check that a username names a fake Open edX account.

    Args:
        username: The username to check.

    Raises:
        ValueError: If the username is not in ACCOUNT_IDS.
    """
    if username not in ACCOUNT_IDS:
        raise ValueError(f"Unknown fake Open edX username: {username!r}.")


def remove_member(username: str) -> None:
    """Remove a member from the fake roster, so the roster endpoints stop listing them.

    The account itself still resolves, because removal is an enrolment fact, not an account fact.

    Args:
        username: A username from ACCOUNT_IDS.

    Raises:
        ValueError: If the username is not a fake Open edX account.
    """
    _require_known(username)
    _write_roster(removed_usernames() | {username})


def restore_member(username: str) -> None:
    """Put a removed member back on the fake roster.

    Args:
        username: A username from ACCOUNT_IDS.

    Raises:
        ValueError: If the username is not a fake Open edX account.
    """
    _require_known(username)
    _write_roster(removed_usernames() - {username})


def reset_roster() -> None:
    """Forget every removal, so the roster is back to its fixed fixture state."""
    _roster_path().unlink(missing_ok=True)


def _error(status: int, detail: str) -> JsonResponse:
    """Build a JSON error body in the shape Open edX's REST API uses.

    Args:
        status: HTTP status code.
        detail: Human-readable reason.

    Returns:
        The error response.
    """
    return JsonResponse({"detail": detail}, status=status)


def _connector_credentials_valid(request: HttpRequest) -> bool:
    """Check the connector's HTTP Basic credentials against the fixture pair.

    Both parts are compared in constant time. A malformed header is simply not valid.

    Args:
        request: The incoming token request.

    Returns:
        True only when the Basic header carries the connector's client id and secret.
    """
    header: str = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, encoded = header.partition(" ")
    if scheme != "Basic":
        return False
    try:
        decoded = base64.b64decode(encoded, validate=True).decode("latin-1")
    except ValueError:  # binascii.Error and non-ASCII input are both ValueError
        return False
    client_id, separator, secret = decoded.partition(":")
    if not separator:
        return False
    id_matches = secrets.compare_digest(client_id.encode(), CONNECTOR_CLIENT_ID.encode())
    secret_matches = secrets.compare_digest(secret.encode(), CONNECTOR_CLIENT_SECRET.encode())
    return id_matches and secret_matches


# Authorization schemes each endpoint takes, as the real LMS does. The course, enrolment, cohort
# and account APIs take an opaque Bearer token or a JWT. The instructor role-members view takes
# only the JWT (its default DRF authentication is JwtAuthentication and session). The Teams views
# take only the opaque Bearer token.
_ANY_TOKEN: frozenset[str] = frozenset({"Bearer", "JWT"})
_JWT_ONLY: frozenset[str] = frozenset({"JWT"})
_OPAQUE_ONLY: frozenset[str] = frozenset({"Bearer"})


def _token_is_accepted(request: HttpRequest, accepted: frozenset[str]) -> bool:
    """Check the request's token against the fixture token of each accepted scheme.

    Args:
        request: The incoming API request.
        accepted: Authorization schemes the endpoint takes ("Bearer" and/or "JWT").

    Returns:
        True only when the header uses an accepted scheme with that scheme's fixture token. The
        token is compared in constant time.
    """
    header: str = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, token = header.partition(" ")
    if scheme not in accepted:
        return False
    expected = ACCESS_TOKEN if scheme == "Bearer" else JWT_ACCESS_TOKEN
    return secrets.compare_digest(token.encode(), expected.encode())


def _require_token(
    accepted: frozenset[str],
) -> Callable[[Callable[..., HttpResponse]], Callable[..., HttpResponse]]:
    """Build a decorator that refuses a view call without a token of an accepted scheme.

    Args:
        accepted: Authorization schemes the protected view takes.

    Returns:
        A decorator. The decorated view answers 401 JSON without an accepted token, and otherwise
        calls the view.
    """

    def decorator(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        """Wrap one view with the token check.

        Args:
            view: The view to protect.

        Returns:
            The wrapped view.
        """

        @functools.wraps(view)
        def wrapper(request: HttpRequest, *args: object, **kwargs: object) -> HttpResponse:
            """Check the token, then call the protected view.

            Args:
                request: The incoming API request.
                *args: Positional arguments for the view.
                **kwargs: Keyword arguments for the view, such as the course id.

            Returns:
                The view's response, or a 401 JSON error.
            """
            if not _token_is_accepted(request, accepted):
                return _error(401, "Authentication credentials were not provided or are invalid.")
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


def _iso(moment: datetime) -> str:
    """Format a timestamp as ISO-8601 in UTC with a Z suffix, as the Courses API does.

    Args:
        moment: An aware datetime.

    Returns:
        The formatted timestamp, for example ``2026-10-04T12:00:00Z``.
    """
    return moment.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _course_payload() -> dict[str, str]:
    """Describe the demo course with a date range that is current at request time.

    The course started 30 days ago and ends 120 days from now, so it never expires.

    Returns:
        The course in the Courses API shape.
    """
    now = timezone.now()
    return {
        "id": COURSE_ID,
        "name": COURSE_NAME,
        "number": COURSE_NUMBER,
        "start": _iso(now - timedelta(days=30)),
        "end": _iso(now + timedelta(days=120)),
    }


@csrf_exempt
@require_POST
def token_view(request: HttpRequest) -> HttpResponse:
    """Issue the token for the connector's client_credentials grant.

    The connector sends its client id and secret as HTTP Basic credentials and the grant type as
    a form field. Any other combination is refused with 401. An opaque Bearer token is issued
    unless the request asks for token_type=jwt, which gets a JWT.

    Args:
        request: The token request.

    Returns:
        The token response, or a 401 JSON error.
    """
    if not _connector_credentials_valid(request):
        return _error(401, "Client authentication failed.")
    if request.POST.get("grant_type") != "client_credentials":
        return _error(401, "Unsupported grant type.")
    if request.POST.get("token_type", "").lower() == "jwt":
        return JsonResponse(
            {
                "access_token": JWT_ACCESS_TOKEN,
                "token_type": "JWT",
                "expires_in": TOKEN_EXPIRES_IN_SECONDS,
            }
        )
    return JsonResponse(
        {
            "access_token": ACCESS_TOKEN,
            "token_type": "Bearer",
            "expires_in": TOKEN_EXPIRES_IN_SECONDS,
        }
    )


@require_GET
@_require_token(_ANY_TOKEN)
def catalogue_view(request: HttpRequest) -> HttpResponse:
    """List the courses in the catalogue, which is the demo course alone.

    Args:
        request: The incoming API request.

    Returns:
        A single page of courses with no next page.
    """
    return JsonResponse(
        {"results": [_course_payload()], "pagination": {"next": None}, "next": None}
    )


@require_GET
@_require_token(_ANY_TOKEN)
def course_view(request: HttpRequest, course_id: str) -> HttpResponse:
    """Describe one course by its id, with 404 for any other id.

    Args:
        request: The incoming API request.
        course_id: The course key from the URL, already percent-decoded by Django.

    Returns:
        The course record, or a 404 JSON error.
    """
    if course_id != COURSE_ID:
        return _error(404, "Course not found.")
    return JsonResponse(_course_payload())


@require_GET
@_require_token(_ANY_TOKEN)
def enrollments_view(request: HttpRequest) -> HttpResponse:
    """List the active learners and instructors of the course, minus the removed members.

    Args:
        request: The incoming API request, which must name the course in ``course_id``.

    Returns:
        A single page of enrolment rows, a 400 when ``course_id`` is missing, or a 404.
    """
    course_id = request.GET.get("course_id", "")
    if not course_id:
        return _error(400, "course_id is required.")
    if course_id != COURSE_ID:
        return _error(404, "Course not found.")
    removed = removed_usernames()
    results = [
        {
            "user": username,
            "is_active": True,
            "mode": "audit",
            "course_details": {"course_id": COURSE_ID},
        }
        for username in ENROLLED_USERNAMES
        if username not in removed
    ]
    return JsonResponse({"results": results, "next": None})


@csrf_exempt
@require_POST
@_require_token(_JWT_ONLY)
def role_members_view(request: HttpRequest, course_id: str) -> HttpResponse:
    """List the members of one course role, in the shape ListCourseRoleMembersView returns.

    The members sit under the role name, beside ``count``, ``num_pages`` and ``current_page``.
    ``page`` defaults to 1 and ``page_size`` to 20, and ``page_size`` is capped at 100, as the
    LMS serializer caps it.

    Args:
        request: The incoming API request, with a JSON body that names the ``rolename``.
        course_id: The course key from the URL.

    Returns:
        The role members on the requested page, or a 400 or 404 JSON error.
    """
    if course_id != COURSE_ID:
        return _error(404, "Course not found.")
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        return _error(400, "The request body must be JSON.")
    rolename = body.get("rolename") if isinstance(body, dict) else None
    if not isinstance(rolename, str) or rolename not in ROLE_MEMBERS:
        return _error(400, "rolename must be 'instructor' or 'staff'.")
    page = body.get("page", 1)
    page_size = body.get("page_size", 20)
    if not _is_int_between(page, 1, None) or not _is_int_between(page_size, 1, 100):
        return _error(400, "page must be at least 1, and page_size must be from 1 to 100.")
    removed = removed_usernames()
    members = [name for name in ROLE_MEMBERS[rolename] if name not in removed]
    start = (page - 1) * page_size
    rows = [
        {"username": name, **ROLE_MEMBER_PROFILES[name]}
        for name in members[start : start + page_size]
    ]
    count = len(members)
    return JsonResponse(
        {
            "course_id": COURSE_ID,
            rolename: rows,
            "count": count,
            "num_pages": max(1, (count + page_size - 1) // page_size),
            "current_page": page,
        }
    )


def _is_int_between(value: object, low: int, high: int | None) -> bool:
    """Check that a JSON value is an integer in range. A boolean is not an integer here.

    Args:
        value: The decoded JSON value.
        low: The smallest accepted value.
        high: The largest accepted value, or None for no upper limit.

    Returns:
        True when the value is an int (not a bool) within the range.
    """
    if type(value) is not int or value < low:
        return False
    return high is None or value <= high


@require_GET
@_require_token(_ANY_TOKEN)
def cohorts_view(request: HttpRequest, course_id: str) -> HttpResponse:
    """List the cohorts of the course, which is one cohort.

    Args:
        request: The incoming API request.
        course_id: The course key from the URL.

    Returns:
        The cohort list on a single page, or a 404 JSON error.
    """
    if course_id != COURSE_ID:
        return _error(404, "Course not found.")
    return JsonResponse(
        {"results": [{"id": COHORT_ID, "name": COHORT_NAME}], "num_pages": 1, "next": None}
    )


@require_GET
@_require_token(_ANY_TOKEN)
def cohort_users_view(request: HttpRequest, course_id: str, cohort_id: str) -> HttpResponse:
    """List the members of one cohort, minus the removed members.

    Args:
        request: The incoming API request.
        course_id: The course key from the URL.
        cohort_id: The cohort id from the URL.

    Returns:
        The cohort members on a single page, or a 404 JSON error for an unknown course or cohort.
    """
    if course_id != COURSE_ID or int(cohort_id) != COHORT_ID:
        return _error(404, "Cohort not found.")
    removed = removed_usernames()
    results = [{"username": name} for name in COHORT_USERNAMES if name not in removed]
    return JsonResponse({"results": results, "num_pages": 1, "next": None})


@require_GET
@_require_token(_OPAQUE_ONLY)
def empty_list_view(request: HttpRequest) -> HttpResponse:
    """Serve an empty list, the shape of teams and team memberships in the demo course.

    Args:
        request: The incoming API request.

    Returns:
        An empty single page.
    """
    return JsonResponse({"results": [], "next": None})


@require_GET
@_require_token(_ANY_TOKEN)
def accounts_view(request: HttpRequest) -> HttpResponse:
    """Resolve usernames to numeric account ids, for the known usernames only.

    Removed members still resolve, because removal does not delete the account.

    Args:
        request: The incoming API request, with ``username`` as a comma-separated list.

    Returns:
        A JSON list of ``{"id": int, "username": str}`` objects, which omits unknown usernames.
    """
    requested = request.GET.get("username", "").split(",")
    names = list(dict.fromkeys(name for name in requested if name))
    accounts = [
        {"id": ACCOUNT_IDS[name], "username": name} for name in names if name in ACCOUNT_IDS
    ]
    return JsonResponse(accounts, safe=False)


urlpatterns = [
    re_path(r"^oauth2/access_token/?$", token_view, name="openedx_token"),
    re_path(r"^api/courses/v1/courses/?$", catalogue_view, name="openedx_catalogue"),
    re_path(
        r"^api/courses/v1/courses/(?P<course_id>[^/]+)/?$",
        course_view,
        name="openedx_course",
    ),
    re_path(r"^api/enrollment/v1/enrollments/?$", enrollments_view, name="openedx_enrollments"),
    re_path(
        r"^courses/(?P<course_id>[^/]+)/instructor/api/list_course_role_members/?$",
        role_members_view,
        name="openedx_role_members",
    ),
    re_path(
        r"^api/cohorts/v1/courses/(?P<course_id>[^/]+)/cohorts/?$",
        cohorts_view,
        name="openedx_cohorts",
    ),
    re_path(
        r"^api/cohorts/v1/courses/(?P<course_id>[^/]+)/cohorts/(?P<cohort_id>\d+)/users/?$",
        cohort_users_view,
        name="openedx_cohort_users",
    ),
    re_path(r"^api/team/v0/teams/?$", empty_list_view, name="openedx_teams"),
    re_path(
        r"^api/team/v0/team_membership/?$",
        empty_list_view,
        name="openedx_team_membership",
    ),
    re_path(r"^api/user/v1/accounts/?$", accounts_view, name="openedx_accounts"),
]
