"""The launch-time JWKS fetch of dynamically registered platforms goes through the SSRF guard."""

from __future__ import annotations

import socket
from typing import Any
from unittest import mock

import pytest
import requests

from engage import http_guard
from engage.http_guard import GuardedResponse, GuardError, ResponseTooLarge
from engage.lti.models import LTIRegistration
from engage.lti.services import _jwks_session

JWKS_URL = "https://lms.example.edu/jwks"


def _registration(source: str) -> LTIRegistration:
    """Return an unsaved registration of the given source."""
    return LTIRegistration(
        issuer="https://lms.example.edu",
        client_id="c1",
        auth_login_url="https://lms.example.edu/a",
        auth_token_url="https://lms.example.edu/t",
        platform_jwks_url=JWKS_URL,
        source=source,
    )


def test_manual_registrations_keep_the_plain_session() -> None:
    """Staff vouch for hand-entered URLs, so those keep working on private hosts."""
    session = _jwks_session(_registration("manual"))
    assert type(session).__name__ == "BoundedRequestsSession"


def test_dynamic_registration_fetch_goes_through_the_guard(
    monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    """The guard gets the URL, a size cap, and no private-host allowance in production."""
    settings.DEBUG = False
    fake = mock.Mock(return_value=GuardedResponse(200, b'{"keys": []}', {}))
    monkeypatch.setattr("engage.http_guard.guarded_request", fake)
    response = _jwks_session(_registration("dynamic")).get(JWKS_URL)
    assert response.json() == {"keys": []}
    kwargs = fake.call_args.kwargs
    assert fake.call_args.args == ("GET", JWKS_URL)
    assert kwargs["max_bytes"] == 256 * 1024
    assert kwargs["allow_private"] is False
    assert kwargs["allow_http"] is False


@pytest.mark.parametrize("resolved", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "::1"])
def test_dynamic_registration_jwks_on_an_internal_address_is_refused(
    monkeypatch: pytest.MonkeyPatch, settings: Any, resolved: str
) -> None:
    """A JWKS host that resolves (or rebinds) to an internal address is never connected to."""
    settings.DEBUG = False

    def fake_lookup(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        family = socket.AF_INET6 if ":" in resolved else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (resolved, port))]

    monkeypatch.setattr(http_guard.socket, "getaddrinfo", fake_lookup)
    connect = mock.Mock()
    monkeypatch.setattr(http_guard, "_connection_pool", connect)
    with pytest.raises(requests.exceptions.RequestException):
        _jwks_session(_registration("dynamic")).get(JWKS_URL)
    connect.assert_not_called()


@pytest.mark.parametrize(
    "outcome",
    [
        GuardError(http_guard.REASON_REDIRECT),
        ResponseTooLarge(256 * 1024),
        GuardedResponse(404, b"", {}),
    ],
)
def test_dynamic_registration_jwks_redirect_oversize_and_errors_fail_closed(
    monkeypatch: pytest.MonkeyPatch, outcome: object
) -> None:
    """Redirects, oversize bodies and error statuses are request errors, never a key set."""
    if isinstance(outcome, Exception):
        fake = mock.Mock(side_effect=outcome)
    else:
        fake = mock.Mock(return_value=outcome)
    monkeypatch.setattr("engage.http_guard.guarded_request", fake)
    with pytest.raises(requests.exceptions.RequestException):
        _jwks_session(_registration("dynamic")).get(JWKS_URL)


def test_dynamic_registration_session_refuses_anything_but_get() -> None:
    """The session is a one-purpose tool."""
    with pytest.raises(requests.exceptions.RequestException):
        _jwks_session(_registration("dynamic")).post(JWKS_URL)
