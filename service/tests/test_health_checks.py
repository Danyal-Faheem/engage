"""The network checks of the setup page and ``engage_doctor``: what they ask, and what they say."""

from __future__ import annotations

import io
import socket
from collections.abc import Callable
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from engage.health.lms_checks import check_lti_registrations, check_sign_in
from engage.health.results import CheckResult
from engage.identity.models import LoginProvider
from engage.lti.models import LTIRegistration
from local_server import LocalServer, StubResponse

pytestmark = pytest.mark.django_db


def _provider(**fields: Any) -> LoginProvider:
    """Create an enabled Open edX login provider."""
    values = {
        "kind": "openedx",
        "name": "Campus LMS",
        "base_url": "https://lms.example.edu",
        "client_id": "engage",
        "client_secret_env": "TEST_HEALTH_SECRET",
        **fields,
    }
    return LoginProvider.objects.create(**values)


def _registration(jwks_url: str, **fields: Any) -> LTIRegistration:
    """Create an enabled LTI registration that publishes its keys at ``jwks_url``."""
    return LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="engage",
        auth_login_url="https://lms.example.edu/auth",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url=jwks_url,
        **fields,
    )


def _probe_of(results: Any) -> CheckResult:
    """Return the only finding that came from a request."""
    [result] = [result for result in results if result.network]
    return result


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"base_url": "https://127.0.0.1"}, "its address is private"),
        ({"base_url": "http://lms.example.edu"}, "plain http://"),
        ({"internal_base_url": "http://169.254.169.254"}, "its address is link-local"),
        ({"kind": "oidc", "issuer": "https://127.0.0.1", "base_url": ""}, "its address is private"),
        ({"base_url": "https://no-such-host.invalid"}, "its host name does not resolve"),
    ],
)
def test_a_probe_never_connects_where_sign_in_would_not(
    fields: dict[str, str], reason: str, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard refuses the address, and both texts say why."""
    settings.DEBUG = False
    lookup = socket.getaddrinfo

    def resolve(host: str, *args: Any, **kwargs: Any) -> Any:
        if host == "no-such-host.invalid":
            raise socket.gaierror("Name or service not known")
        return lookup(host, *args, **kwargs)

    monkeypatch.setattr("engage.http_guard.socket.getaddrinfo", resolve)
    _provider(**fields)

    result = _probe_of(check_sign_in(network=True))

    assert result.level == "warn"
    assert reason in result.page
    assert reason in result.command


def test_a_key_set_that_staff_typed_may_be_private_and_one_from_the_platform_may_not(
    settings: Any, local_server: Callable[..., LocalServer]
) -> None:
    """The check follows the launches: they read the first key set and refuse the second."""
    settings.DEBUG = False
    server = local_server()
    server.responder = lambda _request: StubResponse(200, body=b'{"keys": []}')
    registration = _registration(f"http://127.0.0.1:{server.port}/jwks")

    assert _probe_of(check_lti_registrations(network=True)).level == "ok"
    assert len(server.requests) == 1

    registration.source = LTIRegistration.Source.DYNAMIC
    registration.save()
    assert _probe_of(check_lti_registrations(network=True)).level == "warn"
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    "response",
    [
        StubResponse(200, body=b"x" * 200_000),
        StubResponse(200, chunks=[b"x" * 1000] * 50),
        StubResponse(200, headers={"Content-Encoding": "gzip"}, body=b"not really gzip"),
        StubResponse(200, body=b""),
        StubResponse(302, headers={"Location": "https://elsewhere.example.edu/"}),
    ],
    ids=["large", "streamed", "compressed", "empty", "redirect"],
)
def test_any_answer_shows_that_the_lms_can_be_reached(
    response: StubResponse, local_server: Callable[..., LocalServer]
) -> None:
    """Only the status counts, so the guard's rules for a body do not make an LMS look down."""
    server = local_server()
    server.responder = lambda _request: response
    _provider(internal_base_url=f"http://127.0.0.1:{server.port}")

    result = _probe_of(check_sign_in(network=True))

    assert result.level == "ok"
    assert result.page == "The LMS of login provider 'Campus LMS' can be reached."
    assert len(server.requests) == 1


def test_no_request_is_sent_unless_network_checks_are_on(
    local_server: Callable[..., LocalServer],
) -> None:
    """The setup page runs the same checks inside a web request, without the network."""
    server = local_server()
    url = f"http://127.0.0.1:{server.port}"
    _provider(internal_base_url=url)
    _registration(url)

    results = [*check_sign_in(network=False), *check_lti_registrations(network=False)]

    assert results
    assert not any(result.network for result in results)
    assert server.requests == []


def test_one_broken_row_does_not_hide_the_other_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """A check that raises becomes one failure without the text of the exception."""
    monkeypatch.setenv("TEST_HEALTH_SECRET", "secret-value")
    _provider(name="Broken", kind="canvas", base_url="https://canvas.example.edu")
    _provider(name="Working")
    read = LoginProvider.client_secret.fget  # type: ignore[attr-defined]

    def client_secret(self: LoginProvider) -> str:
        if self.name == "Broken":
            raise RuntimeError("Authorization: Bearer secret-value")
        return str(read(self))

    def stop() -> Any:
        raise ValueError("secret-value")

    monkeypatch.setattr(LoginProvider, "client_secret", property(client_secret))
    monkeypatch.setattr("engage.health.install_checks.key_problem", stop)
    out = io.StringIO()

    with pytest.raises(CommandError):
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)

    lines = out.getvalue().splitlines()
    assert "[FAIL] Encryption key: this check could not finish (ValueError)." in lines
    assert "[FAIL] Login provider 'Broken': this check could not finish (RuntimeError)." in lines
    assert any(line.startswith("[OK]   LoginProvider 'Working'") for line in lines)
    assert any("SECURE_PROXY_SSL_HEADER" in line for line in lines)
    assert "secret-value" not in out.getvalue()
