"""Redaction of bearer tokens that the app carries in URL paths, in gunicorn and app logs."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import pytest
from gunicorn.glogging import Logger

from engage.project.gunicorn_logging import RedactingGunicornLogger
from engage.project.observability import scrub_sensitive_text
from engage.project.request_redaction import redact_request_target, redact_secret_paths

SECRET = "SECRET-bearer-7f3a9c"
REDACTED_TOKEN = "[redacted]"

# The gunicorn access format from service/Dockerfile. Keep the two in step.
ACCESS_FORMAT = '%(h)s %(l)s %(u)s %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s "%(a)s" %(L)s'


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (f"/auth/saml/complete/{SECRET}/", f"/auth/saml/complete/{REDACTED_TOKEN}/"),
        (f"/auth/saml/complete/{SECRET}", f"/auth/saml/complete/{REDACTED_TOKEN}"),
        (f"/lti/continue/{SECRET}/", f"/lti/continue/{REDACTED_TOKEN}/"),
        (f"/lti/register/{SECRET}/", f"/lti/register/{REDACTED_TOKEN}/"),
        (f"/lti/deep-link/{SECRET}/picker", f"/lti/deep-link/{REDACTED_TOKEN}/picker"),
        (f"/api/v1/record/{SECRET}/", f"/api/v1/record/{REDACTED_TOKEN}/"),
        (f"/record/{SECRET}", f"/record/{REDACTED_TOKEN}"),
        (f"GET /record/{SECRET} HTTP/1.1", f"GET /record/{REDACTED_TOKEN} HTTP/1.1"),
        # A mounted prefix or an absolute URL in a log line still carries the token.
        (f"/engage/record/{SECRET}", f"/engage/record/{REDACTED_TOKEN}"),
        (
            f"https://engage.example.edu/record/{SECRET}",
            f"https://engage.example.edu/record/{REDACTED_TOKEN}",
        ),
    ],
)
def test_each_secret_route_redacts_its_token_segment(path: str, expected: str) -> None:
    """Every route that puts a bearer token in its path loses only that segment."""
    assert redact_secret_paths(path) == expected
    assert redact_request_target(path) == expected


@pytest.mark.parametrize(
    "path",
    [
        "/lti/deep-link/3f9d2c1e-8a4b-4c6d-9e0f-1a2b3c4d5e6f/return/",
        "/auth/providers/",
        "/auth/login/3f9d2c1e-8a4b-4c6d-9e0f-1a2b3c4d5e6f/",
        "/auth/saml/acs/3f9d2c1e-8a4b-4c6d-9e0f-1a2b3c4d5e6f/",
        "/auth/saml/metadata/3f9d2c1e-8a4b-4c6d-9e0f-1a2b3c4d5e6f/",
        "/lti/launch/",
        "/lti/jwks/",
        "/lti/register/",
        "/api/v1/events/42/",
        "/healthz/",
        "/api/v1/me/record/",
        "/api/v1/me/record/shares/3f9d2c1e-8a4b-4c6d-9e0f-1a2b3c4d5e6f/revoke/",
        "/me/record",
    ],
)
def test_normal_paths_are_unchanged(path: str) -> None:
    """Routes without a bearer token in the path are logged exactly as before."""
    assert redact_secret_paths(path) == path
    assert redact_request_target(path) == path


def test_request_targets_lose_their_query_string() -> None:
    """Query strings can carry tokens, such as calendar feed or OAuth codes, so they are dropped."""
    assert redact_request_target(f"/lti/continue/{SECRET}/?code=abc123&state=x") == (
        f"/lti/continue/{REDACTED_TOKEN}/"
    )
    assert redact_request_target("/api/v1/calendar.ics?token=abc123") == "/api/v1/calendar.ics"


def test_request_line_keeps_method_and_protocol() -> None:
    """The raw request line loses the token and the query, and keeps the method and protocol."""
    line = f"GET /lti/register/{SECRET}/?x=1 HTTP/1.1"
    assert redact_request_target(line) == f"GET /lti/register/{REDACTED_TOKEN}/ HTTP/1.1"


def test_app_log_text_keeps_its_query_string() -> None:
    """The app-side scrubber redacts token paths only, so other log text is not rewritten."""
    message = f"Not Found: /lti/register/{SECRET}/?code=abc"
    scrubbed = scrub_sensitive_text(message)
    assert SECRET not in scrubbed
    assert scrubbed.startswith(f"Not Found: /lti/register/{REDACTED_TOKEN}/")


def test_django_request_log_line_has_the_token_removed() -> None:
    """Django logs request.path on 4xx and 5xx responses, which the app scrubber must redact."""
    scrubbed = scrub_sensitive_text(f"Not Found: /auth/saml/complete/{SECRET}/")
    assert scrubbed == f"Not Found: /auth/saml/complete/{REDACTED_TOKEN}/"


def _logger() -> RedactingGunicornLogger:
    """Build the logger without gunicorn's setup, which installs handlers on global loggers."""
    logger = RedactingGunicornLogger.__new__(RedactingGunicornLogger)
    logger.error_log = logging.getLogger("engage.test.gunicorn.error")
    return logger


def test_access_line_never_contains_the_token() -> None:
    """The access line written with the Dockerfile format has the token and query removed."""
    raw_target = f"/lti/continue/{SECRET}/?state=oauth-state"
    environ: dict[str, Any] = {
        "REMOTE_ADDR": "10.0.0.7",
        "REQUEST_METHOD": "GET",
        "PATH_INFO": f"/lti/continue/{SECRET}/",
        "QUERY_STRING": "state=oauth-state",
        "RAW_URI": raw_target,
        "SERVER_PROTOCOL": "HTTP/1.1",
        "HTTP_USER_AGENT": "test-agent/1.0",
        "HTTP_REFERER": f"https://lms.example.edu/lti/register/{SECRET}/",
    }

    class Response:
        status = "302 FOUND"
        headers: list[tuple[str, str]] = []
        sent = 0

    class Request:
        headers: list[tuple[str, str]] = []

    atoms = _logger().atoms(Response(), Request(), environ, timedelta(milliseconds=12))
    line = ACCESS_FORMAT % atoms

    assert SECRET not in line
    assert "state=oauth-state" not in line
    assert f'"GET /lti/continue/{REDACTED_TOKEN}/ HTTP/1.1"' in line


def test_access_line_for_a_normal_path_is_unchanged() -> None:
    """A path without a token is logged as gunicorn would log it."""
    environ: dict[str, Any] = {
        "REMOTE_ADDR": "10.0.0.7",
        "REQUEST_METHOD": "GET",
        "PATH_INFO": "/api/v1/events/",
        "QUERY_STRING": "",
        "RAW_URI": "/api/v1/events/",
        "SERVER_PROTOCOL": "HTTP/1.1",
    }

    class Response:
        status = "200 OK"
        headers: list[tuple[str, str]] = []
        sent = 17

    class Request:
        headers: list[tuple[str, str]] = []

    atoms = _logger().atoms(Response(), Request(), environ, timedelta(milliseconds=3))
    assert atoms["U"] == "/api/v1/events/"
    assert atoms["r"] == "GET /api/v1/events/ HTTP/1.1"


def test_error_log_redacts_the_request_uri_argument(caplog: pytest.LogCaptureFixture) -> None:
    """Worker errors log ``req.uri`` as an argument, which is redacted with its query string."""
    caplog.set_level(logging.DEBUG, logger="engage.test.gunicorn.error")
    uri = f"/lti/deep-link/{SECRET}/picker?x=1"

    _logger().exception("Error handling request %s", uri)

    messages = [record.getMessage() for record in caplog.records]
    assert messages == [f"Error handling request /lti/deep-link/{REDACTED_TOKEN}/picker"]


def test_warning_text_with_a_request_line_is_redacted(caplog: pytest.LogCaptureFixture) -> None:
    """Preformatted warnings, such as the invalid-request message, have the path redacted too."""
    caplog.set_level(logging.DEBUG, logger="engage.test.gunicorn.error")
    message = f"Invalid request from ip=10.0.0.7: GET /lti/continue/{SECRET}/?code=1 HTTP/1.1"

    _logger().warning(message)

    (record,) = caplog.records
    assert record.getMessage() == (
        f"Invalid request from ip=10.0.0.7: GET /lti/continue/{REDACTED_TOKEN}/ HTTP/1.1"
    )


def test_non_string_messages_pass_through_unchanged(caplog: pytest.LogCaptureFixture) -> None:
    """gunicorn passes exception objects to ``exception``, and those are logged unchanged."""
    caplog.set_level(logging.DEBUG, logger="engage.test.gunicorn.error")

    _logger().exception(RuntimeError("worker failed"))

    (record,) = caplog.records
    assert record.getMessage() == "worker failed"


def test_logger_class_subclasses_the_gunicorn_logger() -> None:
    """The class keeps every gunicorn logging method, so only the redaction is changed."""
    assert issubclass(RedactingGunicornLogger, Logger)
