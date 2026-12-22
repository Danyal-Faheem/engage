"""Unit tests for ConnectorHttpClient and ConnectorHttpError."""

from __future__ import annotations

import email.utils
import io
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests
from django.core.cache import cache

from engage.connectors.adapters.openedx import OPENEDX_ALLOWLIST
from engage.connectors.http import (
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_READ_TIMEOUT,
    TOKEN_TYPE_BEARER,
    TOKEN_TYPE_JWT,
    ConnectorHttpClient,
    ConnectorHttpError,
    endpoint_template,
)
from engage.connectors.models import Connector
from engage.identity.models import LoginProvider


def make_mock_response(
    status_code: int = 200,
    json_data: Any = None,
    text: str = "",
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
    stream_chunks: list[bytes] | None = None,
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
    elif stream_chunks is not None:
        resp._content = False  # Mark unread so iter_content streams
        full_bytes = b"".join(stream_chunks)
        resp.raw = io.BytesIO(full_bytes)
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
def allowlist() -> tuple[tuple[str, re.Pattern[str]], ...]:
    """Provide a standard test allowlist."""
    return (
        ("POST", re.compile(r"^/oauth2/access_token/?$")),
        ("GET", re.compile(r"^/api/courses/v1/courses/.*$")),
        ("GET", re.compile(r"^/api/enrollment/v1/enrollments.*$")),
    )


def test_allowlist_refusal_before_io(connector: Connector, allowlist: Any) -> None:
    """Requests to unallowed paths or methods must be rejected before network I/O."""
    mock_session = MagicMock(spec=requests.Session)
    client = ConnectorHttpClient(connector, allowlist, session=mock_session)

    # 1. Unallowed path
    with pytest.raises(ConnectorHttpError) as exc_info:
        client.get("/api/grades/v1/grades/")
    assert exc_info.value.error_code == "forbidden"
    assert "not in connector allowlist" in exc_info.value.message
    assert mock_session.request.call_count == 0

    # 2. Unallowed method
    with pytest.raises(ConnectorHttpError) as exc_info:
        client.request("DELETE", "/api/courses/v1/courses/123")
    assert exc_info.value.error_code == "forbidden"
    assert mock_session.request.call_count == 0

    # 3. Scheme-relative path must never bypass allowlist via netloc parsing
    with pytest.raises(ConnectorHttpError) as exc_info:
        client.get("//other/api/courses/v1/courses/123")
    assert exc_info.value.error_code == "forbidden"
    assert mock_session.request.call_count == 0


def test_allowlist_matching_success(connector: Connector, allowlist: Any) -> None:
    """Allowed paths and methods pass allowlist check and reach session."""
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.return_value = make_mock_response(200, json_data={"ok": True})
    client = ConnectorHttpClient(connector, allowlist, session=mock_session)

    resp = client.get("/api/courses/v1/courses/?page_size=10")
    assert resp.status_code == 200
    assert mock_session.request.call_count == 1
    call_kwargs = mock_session.request.call_args[1]
    assert call_kwargs["url"] == "http://lms:8000/api/courses/v1/courses/?page_size=10"


def test_url_resolution_internal_and_public(connector: Connector, allowlist: Any) -> None:
    """Relative paths and public base URLs resolve to internal_base_url."""
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.return_value = make_mock_response(200, json_data={})
    client = ConnectorHttpClient(connector, allowlist, session=mock_session)

    # Relative path
    client.get("/api/courses/v1/courses/demo")
    assert mock_session.request.call_args[1]["url"] == "http://lms:8000/api/courses/v1/courses/demo"

    # Public base URL re-routed to internal base URL
    client.get("https://lms.example.edu/api/courses/v1/courses/demo")
    assert mock_session.request.call_args[1]["url"] == "http://lms:8000/api/courses/v1/courses/demo"


def test_timeout_configuration(connector: Connector, allowlist: Any) -> None:
    """Session request must receive default connect 3s and read 20s timeouts."""
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.return_value = make_mock_response(200, json_data={})
    client = ConnectorHttpClient(connector, allowlist, session=mock_session)

    client.get("/api/courses/v1/courses/test")
    assert mock_session.request.call_args[1]["timeout"] == (
        DEFAULT_CONNECT_TIMEOUT,
        DEFAULT_READ_TIMEOUT,
    )


def test_timeout_retry_and_exhaustion(connector: Connector, allowlist: Any) -> None:
    """Network timeouts must be retried up to max_attempts, then raise upstream_error."""
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.side_effect = requests.exceptions.Timeout("Connection timed out")
    client = ConnectorHttpClient(connector, allowlist, backoff_factor=0.0, session=mock_session)

    with patch("time.sleep") as mock_sleep:
        with pytest.raises(ConnectorHttpError) as exc_info:
            client.get("/api/courses/v1/courses/test")
        assert exc_info.value.error_code == "upstream_error"
        assert mock_session.request.call_count == 4
        assert mock_sleep.call_count == 3


def test_max_response_size_content_length(connector: Connector, allowlist: Any) -> None:
    """Responses with Content-Length exceeding max_bytes must raise too_large."""
    mock_session = MagicMock(spec=requests.Session)
    # 5 MB + 1 byte
    oversized = 5 * 1024 * 1024 + 1
    mock_session.request.return_value = make_mock_response(
        200,
        headers={"Content-Length": str(oversized)},
        content=b"x" * 100,
    )
    client = ConnectorHttpClient(connector, allowlist, session=mock_session)

    with pytest.raises(ConnectorHttpError) as exc_info:
        client.get("/api/courses/v1/courses/test")
    assert exc_info.value.error_code == "too_large"


def test_max_response_size_streaming_chunks(connector: Connector, allowlist: Any) -> None:
    """Responses without Content-Length that stream over 5 MB must raise too_large."""
    mock_session = MagicMock(spec=requests.Session)
    # Stream in 1 MB chunks
    chunks = [b"a" * (1024 * 1024)] * 6  # 6 MB total
    mock_session.request.return_value = make_mock_response(200, stream_chunks=chunks)
    client = ConnectorHttpClient(connector, allowlist, session=mock_session)

    with pytest.raises(ConnectorHttpError) as exc_info:
        client.get("/api/courses/v1/courses/test")
    assert exc_info.value.error_code == "too_large"


def test_retry_after_seconds_header(connector: Connector, allowlist: Any) -> None:
    """429 response honoring Retry-After in seconds."""
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.side_effect = [
        make_mock_response(429, headers={"Retry-After": "3"}),
        make_mock_response(200, json_data={"result": "success"}),
    ]
    client = ConnectorHttpClient(connector, allowlist, session=mock_session)

    with patch("time.sleep") as mock_sleep:
        resp = client.get("/api/courses/v1/courses/test")
        assert resp.status_code == 200
        assert mock_session.request.call_count == 2
        mock_sleep.assert_called_once_with(3.0)


def test_retry_after_http_date_header(connector: Connector, allowlist: Any) -> None:
    """503 response honoring Retry-After HTTP-date."""
    target_time = datetime.now(UTC) + timedelta(seconds=12)
    http_date = email.utils.format_datetime(target_time)

    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.side_effect = [
        make_mock_response(503, headers={"Retry-After": http_date}),
        make_mock_response(200, json_data={"ok": True}),
    ]
    client = ConnectorHttpClient(connector, allowlist, session=mock_session)

    with patch("time.sleep") as mock_sleep:
        resp = client.get("/api/courses/v1/courses/test")
        assert resp.status_code == 200
        assert mock_sleep.call_count == 1
        sleep_arg = mock_sleep.call_args[0][0]
        # Should be approximately 12 seconds (allow small margin)
        assert 10.0 <= sleep_arg <= 13.0


def test_exponential_backoff_and_exhaustion_rate_limited(
    connector: Connector,
    allowlist: Any,
) -> None:
    """429 response without Retry-After uses exponential backoff and raises rate_limited."""
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.side_effect = [
        make_mock_response(429),
        make_mock_response(429),
        make_mock_response(429),
        make_mock_response(429),
    ]
    client = ConnectorHttpClient(connector, allowlist, backoff_factor=1.0, session=mock_session)

    with patch("time.sleep") as mock_sleep:
        with pytest.raises(ConnectorHttpError) as exc_info:
            client.get("/api/courses/v1/courses/test")
        assert exc_info.value.error_code == "rate_limited"
        assert exc_info.value.status_code == 429
        assert mock_session.request.call_count == 4
        # Exponential backoff calls: 1.0, 2.0, 4.0
        assert mock_sleep.call_args_list == [
            ((1.0,),),
            ((2.0,),),
            ((4.0,),),
        ]


def test_token_caching_and_expiration(connector: Connector, allowlist: Any) -> None:
    """get_access_token caches each token type under its own key for expires_in - 60s."""
    cache.clear()
    client = ConnectorHttpClient(connector, allowlist)

    fetch_mock = MagicMock(return_value=("token-12345", 3600))
    token1 = client.get_access_token(TOKEN_TYPE_BEARER, fetch_mock)
    assert token1 == "token-12345"
    assert fetch_mock.call_count == 1
    fetch_mock.assert_called_with(TOKEN_TYPE_BEARER)

    # Second call uses cache
    token2 = client.get_access_token(TOKEN_TYPE_BEARER, fetch_mock)
    assert token2 == "token-12345"
    assert fetch_mock.call_count == 1

    # Verify cache key exists, scoped to the connector config and token type
    bearer_key = client._token_cache_key(TOKEN_TYPE_BEARER)
    jwt_key = client._token_cache_key(TOKEN_TYPE_JWT)
    assert bearer_key.startswith(f"connector:{connector.id}:")
    assert bearer_key.endswith(":token:bearer")
    assert cache.get(bearer_key) == "token-12345"
    assert cache.get(jwt_key) is None


def test_token_cache_key_isolates_connector_url_and_client_id_changes(
    connector: Connector, allowlist: Any
) -> None:
    """Changing base_url, internal_base_url, or client_id isolates cached tokens."""
    cache.clear()
    client = ConnectorHttpClient(connector, allowlist)
    fetch_mock = MagicMock(side_effect=["tok-1", "tok-2", "tok-3", "tok-4"])

    def fetcher(_kind: str) -> tuple[str, int]:
        return (fetch_mock(), 3600)

    assert client.get_access_token(TOKEN_TYPE_BEARER, fetcher) == "tok-1"
    assert client.get_access_token(TOKEN_TYPE_BEARER, fetcher) == "tok-1"

    connector.base_url = "https://other-lms.example.edu"
    assert client.get_access_token(TOKEN_TYPE_BEARER, fetcher) == "tok-2"

    connector.internal_base_url = "http://other-internal:8000"
    assert client.get_access_token(TOKEN_TYPE_BEARER, fetcher) == "tok-3"

    connector.client_id = "new-client-id"
    assert client.get_access_token(TOKEN_TYPE_BEARER, fetcher) == "tok-4"
    assert fetch_mock.call_count == 4


def test_token_cache_is_independent_per_type(connector: Connector, allowlist: Any) -> None:
    """Bearer and JWT tokens never share a cache entry, and invalidating one keeps the other."""
    cache.clear()
    client = ConnectorHttpClient(connector, allowlist)
    fetch_mock = MagicMock(side_effect=lambda kind: (f"{kind}-token", 3600))

    assert client.get_access_token(TOKEN_TYPE_BEARER, fetch_mock) == "bearer-token"
    assert client.get_access_token(TOKEN_TYPE_JWT, fetch_mock) == "jwt-token"
    assert fetch_mock.call_count == 2

    client.invalidate_token_cache(TOKEN_TYPE_JWT)
    assert client.get_access_token(TOKEN_TYPE_BEARER, fetch_mock) == "bearer-token"
    assert fetch_mock.call_count == 2
    assert client.get_access_token(TOKEN_TYPE_JWT, fetch_mock) == "jwt-token"
    assert fetch_mock.call_count == 3


def test_unknown_token_type_is_rejected(connector: Connector, allowlist: Any) -> None:
    """A token type the client does not know is a programming error, not a sent header."""
    client = ConnectorHttpClient(connector, allowlist)
    with pytest.raises(ValueError, match="Unknown token type"):
        client.get_access_token("basic", MagicMock(return_value=("t", 3600)))


def test_authorization_scheme_follows_token_type_per_path(
    connector: Connector, allowlist: Any
) -> None:
    """Each request sends the scheme of the token type its path requires, on the first try."""
    cache.clear()
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.return_value = make_mock_response(200, json_data={})

    def token_type_for(path: str) -> str:
        return TOKEN_TYPE_BEARER if path.startswith("/api/courses/") else TOKEN_TYPE_JWT

    tokens = {TOKEN_TYPE_BEARER: "opaque-1", TOKEN_TYPE_JWT: "jwt-1"}
    client = ConnectorHttpClient(
        connector,
        allowlist,
        token_fetcher=lambda kind: (tokens[kind], 3600),
        token_type_for=token_type_for,
        session=mock_session,
    )

    client.get("/api/courses/v1/courses/test")
    client.get("/api/enrollment/v1/enrollments?course_id=x")

    headers = [
        call.kwargs["headers"]["Authorization"] for call in mock_session.request.call_args_list
    ]
    assert headers == ["Bearer opaque-1", "JWT jwt-1"]


def test_401_refreshes_only_the_token_type_that_was_refused(
    connector: Connector, allowlist: Any
) -> None:
    """A 401 on a JWT request invalidates and refetches only the JWT, and the retry uses it."""
    cache.clear()
    fetch_mock = MagicMock(side_effect=lambda kind: (f"{kind}-fresh", 3600))
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.side_effect = [
        make_mock_response(401),
        make_mock_response(200, json_data={"ok": True}),
    ]
    client = ConnectorHttpClient(
        connector,
        allowlist,
        token_fetcher=fetch_mock,
        token_type_for=lambda _path: TOKEN_TYPE_JWT,
        session=mock_session,
    )
    client.get_access_token(TOKEN_TYPE_BEARER, fetch_mock)
    cache.set(client._token_cache_key(TOKEN_TYPE_JWT), "jwt-stale", timeout=3600)

    assert client.get("/api/enrollment/v1/enrollments").status_code == 200
    assert mock_session.request.call_args_list[0].kwargs["headers"]["Authorization"] == (
        "JWT jwt-stale"
    )
    assert mock_session.request.call_args_list[1].kwargs["headers"]["Authorization"] == (
        "JWT jwt-fresh"
    )
    assert fetch_mock.call_args_list == [((TOKEN_TYPE_BEARER,),), ((TOKEN_TYPE_JWT,),)]
    assert cache.get(client._token_cache_key(TOKEN_TYPE_BEARER)) == "bearer-fresh"


def test_401_cache_clearing_and_retry_once(connector: Connector, allowlist: Any) -> None:
    """Receiving 401 must invalidate token cache, fetch a new token, and retry once."""
    cache.clear()
    fetch_mock = MagicMock(side_effect=[("token-initial", 3600), ("token-refreshed", 3600)])

    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.side_effect = [
        make_mock_response(401),
        make_mock_response(200, json_data={"data": "authorized"}),
    ]

    client = ConnectorHttpClient(
        connector,
        allowlist,
        token_fetcher=fetch_mock,
        session=mock_session,
    )
    resp = client.get("/api/courses/v1/courses/test")

    assert resp.status_code == 200
    assert mock_session.request.call_count == 2
    assert fetch_mock.call_count == 2

    # First request sent token-initial, second sent token-refreshed
    first_call_headers = mock_session.request.call_args_list[0][1]["headers"]
    second_call_headers = mock_session.request.call_args_list[1][1]["headers"]
    assert first_call_headers["Authorization"] == "Bearer token-initial"
    assert second_call_headers["Authorization"] == "Bearer token-refreshed"


def test_401_repeated_failure_raises_auth_failed(connector: Connector, allowlist: Any) -> None:
    """Receiving 401 on retry must raise auth_failed error."""
    cache.clear()
    fetch_mock = MagicMock(return_value=("token-abc", 3600))

    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.side_effect = [
        make_mock_response(401),
        make_mock_response(401),
    ]

    client = ConnectorHttpClient(
        connector,
        allowlist,
        token_fetcher=fetch_mock,
        session=mock_session,
    )
    with pytest.raises(ConnectorHttpError) as exc_info:
        client.get("/api/courses/v1/courses/test")

    assert exc_info.value.error_code == "auth_failed"
    assert exc_info.value.status_code == 401


@pytest.mark.parametrize(
    ("method", "statuses", "max_attempts", "sent", "error"),
    [
        # A caller that allows one attempt still gets the retry with the new token.
        ("GET", [401, 200], 1, 2, None),
        ("GET", [401, 401, 200], 1, 2, "auth_failed"),
        # A lasting 401 ends after one new token, however many attempts are left.
        ("GET", [401, 401, 200], 3, 2, "auth_failed"),
        # The retries of a sync still end: one request more than its three attempts at most.
        ("GET", [401, 503, 503, 503, 200], 3, 4, "upstream_error"),
        ("GET", [503, 503, 401, 200], 3, 4, None),
        # What the LMS accepted is never sent again.
        ("POST", [200, 200], 3, 1, None),
        ("POST", [401, 200, 200], 3, 2, None),
        ("POST", [401, 200, 200], 1, 2, None),
    ],
)
def test_a_new_token_after_a_401_costs_no_attempt(
    method: str,
    statuses: list[int],
    max_attempts: int,
    sent: int,
    error: str | None,
    connector: Connector,
) -> None:
    """One refused token is replaced once, and the failures after it are retried as usual."""
    cache.clear()
    session = MagicMock(spec=requests.Session)
    session.request.side_effect = [make_mock_response(status) for status in statuses]
    fetch_token = MagicMock(side_effect=[("old", 3600), ("new", 3600)])
    client = ConnectorHttpClient(
        connector,
        [(method, re.compile(r"^/api/thing$"))],
        token_fetcher=fetch_token,
        session=session,
        max_attempts=max_attempts,
        backoff_factor=0,
    )

    if error is None:
        assert client.request(method, "/api/thing").status_code == 200
    else:
        with pytest.raises(ConnectorHttpError) as exc_info:
            client.request(method, "/api/thing")
        assert exc_info.value.error_code == error

    assert session.request.call_count == sent
    assert fetch_token.call_count == (2 if 401 in statuses else 1)


def test_redaction_in_logs_and_exceptions(
    connector: Connector,
    allowlist: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Tokens and client secrets must never appear in logger output or exception strings."""
    secret_token = "secret-token-xyz-12345"
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.return_value = make_mock_response(200, json_data={"ok": True})

    client = ConnectorHttpClient(
        connector,
        allowlist,
        token_fetcher=lambda _token_type: (secret_token, 3600),
        session=mock_session,
    )

    with caplog.at_level(logging.DEBUG):
        client.get("/api/courses/v1/courses/test")

    captured_logs = caplog.text
    # Secret token must not be in logs
    assert secret_token not in captured_logs
    assert "[REDACTED]" in captured_logs

    # Secret must not appear in repr
    assert connector.client_secret not in repr(client)
    assert secret_token not in repr(client)

    # Exception string must be clean
    err = ConnectorHttpError("auth_failed", 401, "Authentication failed")
    assert secret_token not in str(err)
    assert connector.client_secret not in str(err)


def test_retry_after_is_capped(connector: Connector, allowlist: Any) -> None:
    """An upstream Retry-After cannot park the worker for longer than the cap."""
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.side_effect = [
        make_mock_response(429, headers={"Retry-After": "86400"}),
        make_mock_response(200, json_data={"ok": True}),
    ]
    client = ConnectorHttpClient(connector, allowlist, session=mock_session)

    with patch("time.sleep") as mock_sleep:
        assert client.get("/api/courses/v1/courses/test").status_code == 200
    mock_sleep.assert_called_once_with(60.0)


def test_redirects_are_refused_not_followed(connector: Connector, allowlist: Any) -> None:
    """A 3xx is an error, and requests are sent with redirects disabled."""
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.return_value = make_mock_response(
        302, headers={"Location": "https://evil.example.net/steal"}
    )
    client = ConnectorHttpClient(connector, allowlist, session=mock_session)

    with pytest.raises(ConnectorHttpError) as exc_info:
        client.get("/api/courses/v1/courses/test")
    assert exc_info.value.error_code == "upstream_error"
    assert exc_info.value.status_code == 302
    assert mock_session.request.call_args.kwargs["allow_redirects"] is False


def test_absolute_url_on_foreign_host_refused_before_token(
    connector: Connector, allowlist: Any
) -> None:
    """A pagination link to another host is refused before any bearer token is fetched."""
    mock_session = MagicMock(spec=requests.Session)
    token_fetcher = MagicMock(return_value=("token", 3600))
    client = ConnectorHttpClient(
        connector, allowlist, token_fetcher=token_fetcher, session=mock_session
    )

    with pytest.raises(ConnectorHttpError) as exc_info:
        client.get("https://evil.example.net/api/courses/v1/courses/?cursor=2")
    assert exc_info.value.error_code == "forbidden"
    assert token_fetcher.call_count == 0
    assert mock_session.request.call_count == 0


def test_lookalike_host_is_refused(connector: Connector, allowlist: Any) -> None:
    """A host that merely starts with the connector's public URL is a different origin."""
    mock_session = MagicMock(spec=requests.Session)
    client = ConnectorHttpClient(connector, allowlist, session=mock_session)

    with pytest.raises(ConnectorHttpError) as exc_info:
        client.get("https://lms.example.edu.evil.example/api/courses/v1/courses/?cursor=2")
    assert exc_info.value.error_code == "forbidden"
    assert mock_session.request.call_count == 0


def test_absolute_url_on_connector_origin_is_rebased_to_internal(
    connector: Connector, allowlist: Any
) -> None:
    """A next link on the public origin is sent to the internal base URL with the same path."""
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.return_value = make_mock_response(200, json_data={})
    client = ConnectorHttpClient(connector, allowlist, session=mock_session)

    client.get("https://lms.example.edu/api/courses/v1/courses/?cursor=2")
    assert (
        mock_session.request.call_args.kwargs["url"]
        == "http://lms:8000/api/courses/v1/courses/?cursor=2"
    )


def test_logs_never_contain_query_strings(
    connector: Connector, caplog: pytest.LogCaptureFixture
) -> None:
    """Usernames sent in a query string stay out of logs, including exception text."""
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.side_effect = requests.exceptions.ConnectionError(
        "Max retries exceeded with url: /api/user/v1/accounts?username=alice-secret"
    )
    client = ConnectorHttpClient(connector, OPENEDX_ALLOWLIST, session=mock_session, max_attempts=1)

    with caplog.at_level(logging.DEBUG), pytest.raises(ConnectorHttpError):
        client.get("/api/user/v1/accounts?username=alice-secret,bob-secret")
    assert "alice-secret" not in caplog.text
    assert "bob-secret" not in caplog.text
    assert "/api/user/v1/accounts" in caplog.text


def test_allowlist_matches_path_only_and_exact_segments(connector: Connector) -> None:
    """Only the adapter's exact endpoints pass; a query string cannot widen a rule."""
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.return_value = make_mock_response(200, json_data={})
    client = ConnectorHttpClient(connector, OPENEDX_ALLOWLIST, session=mock_session)

    refused = [
        "/api/enrollment/v1/enrollments_export",
        "/api/courses/v1/courses/course-v1%3AX%2BY%2BZ/extra/../../grades",
        "/api/grades/v1/grades/?x=/api/courses/v1/courses/",
        "/api/user/v1/accountsx",
        "/api/team/v0/topics/",
    ]
    for path in refused:
        with pytest.raises(ConnectorHttpError) as exc_info:
            client.get(path)
        assert exc_info.value.error_code == "forbidden", path
    assert mock_session.request.call_count == 0

    client.get("/api/enrollment/v1/enrollments?course_id=course-v1%3AX%2BY%2BZ&page_size=100")
    assert mock_session.request.call_count == 1


def test_endpoint_template_masks_identifiers_and_drops_the_query() -> None:
    """Course keys and numeric ids are masked, and usernames in a query string never appear."""
    roster = endpoint_template(
        "post",
        "/courses/course-v1%3AOrg%2BCS101%2B2026/instructor/api/list_course_role_members?x=1",
    )
    assert roster == "POST /courses/{course_key}/instructor/api/list_course_role_members"

    users = endpoint_template(
        "GET",
        "https://lms.example.edu/api/cohorts/v1/courses/course-v1%3AO%2BC%2BR/cohorts/7/users/"
        "?username=alice",
    )
    assert users == "GET /api/cohorts/v1/courses/{course_key}/cohorts/{id}/users/"

    accounts = endpoint_template("GET", "/api/user/v1/accounts?username=alice,bob")
    assert accounts == "GET /api/user/v1/accounts"
    assert "alice" not in accounts + users + roster


def test_error_detail_has_status_endpoint_and_transport_class_only() -> None:
    """detail() carries the status, endpoint and transport class, never the message or URL."""
    err = ConnectorHttpError(
        "auth_failed", status_code=401, message="raw secret text", endpoint="POST /x"
    )
    assert err.detail() == "HTTP 401 POST /x"

    cause = requests.exceptions.ConnectionError("GET http://lms/api?username=alice-secret failed")
    with pytest.raises(ConnectorHttpError) as exc_info:
        try:
            raise cause
        except requests.exceptions.ConnectionError as transport_error:
            raise ConnectorHttpError(
                "upstream_error",
                message="Upstream connection error",
                endpoint="GET /api/user/v1/accounts",
            ) from transport_error
    detail = exc_info.value.detail()
    assert detail == "GET /api/user/v1/accounts (ConnectionError)"
    assert "alice-secret" not in detail
    assert "raw secret text" not in err.detail()


def test_client_errors_carry_the_endpoint_template(connector: Connector) -> None:
    """A refused response names its endpoint without the query string."""
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.return_value = make_mock_response(403)
    client = ConnectorHttpClient(connector, OPENEDX_ALLOWLIST, session=mock_session)

    with pytest.raises(ConnectorHttpError) as exc_info:
        client.get("/api/enrollment/v1/enrollments?course_id=course-v1%3AX%2BY%2BZ&page_size=100")
    assert exc_info.value.detail() == "HTTP 403 GET /api/enrollment/v1/enrollments"


def test_transport_error_detail_never_contains_the_url(connector: Connector) -> None:
    """A connection failure on a username lookup leaves the username out of the detail."""
    mock_session = MagicMock(spec=requests.Session)
    mock_session.request.side_effect = requests.exceptions.ConnectionError(
        "Max retries exceeded with url: /api/user/v1/accounts?username=alice-secret"
    )
    client = ConnectorHttpClient(connector, OPENEDX_ALLOWLIST, session=mock_session, max_attempts=1)

    with pytest.raises(ConnectorHttpError) as exc_info:
        client.get("/api/user/v1/accounts?username=alice-secret")
    detail = exc_info.value.detail()
    assert detail == "GET /api/user/v1/accounts (ConnectionError)"
    assert "alice-secret" not in detail


@pytest.mark.django_db
def test_guarded_host_refused_blocks_immediately_without_retry(
    test_login_provider: LoginProvider,
    allowlist: Any,
    settings: Any,
) -> None:
    """Guarded mode refuses private/metadata IPs with forbidden, zero retries, zero connects."""
    settings.DEBUG = False
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = False
    conn = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Metadata Target",
        login_provider=test_login_provider,
        base_url="https://169.254.169.254",
        client_id="c",
        client_secret_env="TEST_CONNECTOR_SECRET",
    )
    client = ConnectorHttpClient(conn, allowlist, backoff_factor=0.0)
    with (
        patch("engage.http_guard._connection_pool") as mock_pool,
        patch("time.sleep") as mock_sleep,
        pytest.raises(ConnectorHttpError) as exc_info,
    ):
        client.get("/api/courses/v1/courses/test")
    assert exc_info.value.error_code == "forbidden"
    assert mock_pool.call_count == 0
    assert mock_sleep.call_count == 0


@pytest.mark.parametrize(
    ("reason", "expected_code"),
    [
        ("redirect", "upstream_error"),
        ("too_large", "too_large"),
        ("encoding", "invalid_payload"),
    ],
)
def test_guarded_terminal_guard_errors_do_not_retry(
    connector: Connector,
    allowlist: Any,
    reason: str,
    expected_code: str,
) -> None:
    """Redirect, too_large, and encoding GuardErrors fail immediately without retrying."""
    from engage.http_guard import GuardError

    client = ConnectorHttpClient(connector, allowlist, backoff_factor=0.0)
    with (
        patch("engage.connectors.http.guarded_request", side_effect=GuardError(reason)) as mock_req,
        patch("time.sleep") as mock_sleep,
        pytest.raises(ConnectorHttpError) as exc_info,
    ):
        client.get("/api/courses/v1/courses/test")
    assert exc_info.value.error_code == expected_code
    assert mock_req.call_count == 1
    assert mock_sleep.call_count == 0


@pytest.mark.parametrize("reason", ["transport", "unresolvable"])
def test_guarded_transient_guard_errors_retry_then_fail(
    connector: Connector,
    allowlist: Any,
    reason: str,
) -> None:
    """Transport and unresolvable GuardErrors retry up to max_attempts before failing."""
    from engage.http_guard import GuardError

    client = ConnectorHttpClient(connector, allowlist, max_attempts=3, backoff_factor=0.0)
    with (
        patch("engage.connectors.http.guarded_request", side_effect=GuardError(reason)) as mock_req,
        patch("time.sleep") as mock_sleep,
        pytest.raises(ConnectorHttpError) as exc_info,
    ):
        client.get("/api/courses/v1/courses/test")
    assert exc_info.value.error_code == "upstream_error"
    assert mock_req.call_count == 3
    assert mock_sleep.call_count == 2


@pytest.mark.django_db
def test_guarded_forwards_query_form_json_and_basic_auth(
    test_login_provider: LoginProvider,
    settings: Any,
    local_server: Any,
) -> None:
    """Guarded mode merges query params, encodes form/JSON bodies, and forwards Basic auth."""
    from requests.auth import HTTPBasicAuth

    from local_server import RecordedRequest, StubResponse

    settings.DEBUG = True
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = True
    srv = local_server()

    def handle(_req: RecordedRequest) -> StubResponse:
        return StubResponse(200, body=b'{"ok": true}', headers={"Content-Type": "application/json"})

    srv.responder = handle
    conn = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Local Guarded",
        login_provider=test_login_provider,
        base_url=f"http://127.0.0.1:{srv.port}",
        client_id="c",
        client_secret_env="TEST_CONNECTOR_SECRET",
    )
    rules = (
        ("GET", re.compile(r"^/api/courses/v1/courses/.*$")),
        ("POST", re.compile(r"^/oauth2/access_token/?$")),
    )
    client = ConnectorHttpClient(conn, rules)

    get_resp = client.get(
        "/api/courses/v1/courses/?existing=1",
        params={"page": "2", "tag": ["a", "b"]},
    )
    assert get_resp.status_code == 200
    assert get_resp.json() == {"ok": True}
    assert srv.requests[0].path == "/api/courses/v1/courses/?existing=1&page=2&tag=a&tag=b"

    form_resp = client.post(
        "/oauth2/access_token",
        data={"grant_type": "client_credentials"},
        auth=HTTPBasicAuth("cid", "csec"),
    )
    assert form_resp.status_code == 200
    assert srv.requests[1].headers["content-type"] == "application/x-www-form-urlencoded"
    assert srv.requests[1].body == b"grant_type=client_credentials"
    assert srv.requests[1].headers["authorization"] == "Basic Y2lkOmNzZWM="

    json_resp = client.post(
        "/oauth2/access_token",
        json={"hello": "world"},
        auth=("u", "p"),
    )
    assert json_resp.status_code == 200
    assert srv.requests[2].headers["content-type"] == "application/json"
    assert json.loads(srv.requests[2].body.decode("utf-8")) == {"hello": "world"}
    assert srv.requests[2].headers["authorization"] == "Basic dTpw"


@pytest.mark.django_db
def test_guarded_redirect_and_too_large_against_local_server(
    test_login_provider: LoginProvider,
    allowlist: Any,
    settings: Any,
    local_server: Any,
) -> None:
    """Guarded mode refuses redirects and oversized bodies from a real server without retrying."""
    from local_server import RecordedRequest, StubResponse

    settings.DEBUG = True
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = True
    srv = local_server()
    conn = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Local Guarded Limits",
        login_provider=test_login_provider,
        base_url=f"http://127.0.0.1:{srv.port}",
        client_id="c",
        client_secret_env="TEST_CONNECTOR_SECRET",
    )
    client = ConnectorHttpClient(conn, allowlist, max_bytes=64, max_attempts=3)

    def redirect_handler(_req: RecordedRequest) -> StubResponse:
        return StubResponse(302, headers={"Location": "https://evil.example.net/"})

    srv.responder = redirect_handler
    with pytest.raises(ConnectorHttpError) as exc_info:
        client.get("/api/courses/v1/courses/test")
    assert exc_info.value.error_code == "upstream_error"
    assert len(srv.requests) == 1

    def big_handler(_req: RecordedRequest) -> StubResponse:
        return StubResponse(200, body=b"x" * 128)

    srv.responder = big_handler
    with pytest.raises(ConnectorHttpError) as exc_info:
        client.get("/api/courses/v1/courses/test")
    assert exc_info.value.error_code == "too_large"
    assert len(srv.requests) == 2
