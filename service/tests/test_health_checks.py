"""The network checks of the setup page and ``engage_doctor``: what they ask, and what they say."""

from __future__ import annotations

import base64
import contextlib
import io
import itertools
import json
import socket
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from cryptography.fernet import Fernet
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.adapters import get_adapter as get_connector_adapter
from engage.connectors.adapters.openedx import OpenEdxConnectorAdapter
from engage.connectors.models import Connector
from engage.events.models import Event
from engage.health.lms_checks import (
    check_connectors,
    check_failed_grades,
    check_lti_registrations,
    check_sign_in,
)
from engage.health.results import CheckResult
from engage.identity.adapters import OAuthExchangeError, get_adapter
from engage.identity.models import LoginProvider
from engage.lti.models import (
    AgsScoreJob,
    EventLineItem,
    LTIContext,
    LTIDeployment,
    LTIRegistration,
)
from engage.organizations.models import Organization
from engage.secret_store import encrypt
from local_server import LocalServer, RecordedRequest, StubResponse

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


@pytest.mark.parametrize("stored", [False, True], ids=["env secret", "stored secret"])
@pytest.mark.parametrize("kind", ["openedx", "moodle", "moodle_core", "canvas"])
def test_a_probe_reaches_a_private_lms_when_sign_in_does(
    kind: str,
    stored: bool,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    local_server: Callable[..., LocalServer],
) -> None:
    """A sign-in that works must not be reported as unreachable, nor a refused one as fine."""
    settings.DEBUG = False
    settings.ENGAGE_SECRETS_KEY = Fernet.generate_key().decode()
    monkeypatch.setenv("TEST_HEALTH_SECRET", "a-secret")
    server = local_server()
    server.responder = lambda _request: StubResponse(200, body=b"{}")
    provider = _provider(
        kind=kind,
        base_url=f"http://127.0.0.1:{server.port}",
        client_secret_encrypted=encrypt("a-secret") if stored else "",
    )
    with contextlib.suppress(OAuthExchangeError):
        get_adapter(provider).exchange("code", "verifier", "https://engage.example.edu/callback")
    sign_in_reaches_it = bool(server.requests)
    server.requests.clear()

    result = _probe_of(check_sign_in(network=True))

    assert (result.level == "ok") is sign_in_reaches_it is bool(server.requests)
    assert sign_in_reaches_it is (kind != "openedx" and not stored)


def test_a_sign_in_through_a_proxy_is_not_called_unreachable(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard ignores proxies, so a probe says nothing about a sign-in that uses one."""
    settings.DEBUG = False
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.edu:3128")
    provider = _provider(kind="moodle", base_url="https://127.0.0.1")

    result = _probe_of(check_sign_in(network=True))
    assert (result.level, "through a proxy" in result.page) == ("info", True)

    provider.kind = "openedx"  # its sign-in is guarded, so it ignores the proxy too
    provider.save()
    assert _probe_of(check_sign_in(network=True)).level == "warn"


def test_a_key_set_behind_a_proxy_is_not_called_unreachable(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A launch reads a key set that staff typed through the proxy, and any other one directly."""
    settings.DEBUG = False
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.edu:3128")
    registration = _registration("https://127.0.0.1/jwks")

    result = _probe_of(check_lti_registrations(network=True))
    assert (result.level, "through a proxy" in result.page) == ("info", True)

    registration.source = LTIRegistration.Source.DYNAMIC
    registration.save()
    assert _probe_of(check_lti_registrations(network=True)).level == "warn"


@pytest.mark.parametrize("kind", ["openedx", "moodle", "moodle_core", "canvas"])
@pytest.mark.parametrize("field", ["base_url", "internal_base_url"])
def test_a_probe_never_reaches_a_cloud_metadata_address(kind: str, field: str) -> None:
    """Also where sign-in itself runs without the guard."""
    _provider(kind=kind, **{field: "http://169.254.169.254"})

    result = _probe_of(check_sign_in(network=True))

    assert result.level == "warn"
    assert "169.254" not in result.page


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


def test_the_page_does_not_tell_a_closed_port_from_a_silent_one(settings: Any) -> None:
    """Otherwise the page could map the ports of a host. The command says which it is."""
    settings.DEBUG = False
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen(1)
        pages, commands = set(), set()
        for port in (silent.getsockname()[1], 1):  # nothing listens on port 1
            _provider(name="LMS", internal_base_url=f"http://127.0.0.1:{port}")
            result = _probe_of(check_sign_in(network=True))
            LoginProvider.objects.all().delete()
            pages.add(result.page)
            commands.add(result.command.rpartition(" (")[2])

    assert pages == {"The LMS of login provider 'LMS' cannot be reached: Engage gets no answer."}
    assert commands == {"TimeoutError).", "ConnectionRefusedError)."}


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


def _score_job(line_item: EventLineItem, name: str, **fields: Any) -> AgsScoreJob:
    """Create the grade job of one student, failed an hour ago unless ``fields`` differ."""
    now = timezone.now()
    values = {
        "target_state": AgsScoreJob.TargetState.PRESENT,
        "event_timestamp": now,
        "status": AgsScoreJob.Status.FAILED,
        "finished_at": now - timedelta(hours=1),
        **fields,
    }
    user = User.objects.create(display_name=f"Student {name}")
    return AgsScoreJob.objects.create(line_item=line_item, user=user, **values)


def test_failed_grades_are_counted_by_error_code_without_naming_a_student() -> None:
    """Only grades that failed in the last week count, and the text of the error stays out."""
    now = timezone.now()
    deployment = LTIDeployment.objects.create(
        registration=_registration("https://lms.example.edu/jwks"), deployment_id="1"
    )
    line_item = EventLineItem.objects.create(
        event=Event.objects.create(
            organization=Organization.objects.create(name="Chess Club", slug="chess"),
            title="Chess Night",
            creator=User.objects.create(display_name="Officer"),
            starts_at=now,
            ends_at=now + timedelta(hours=1),
        ),
        context=LTIContext.objects.create(deployment=deployment, context_id="course"),
        resource_id="engage:event:1",
    )
    [result] = check_failed_grades()
    assert (result.level, result.page) == ("ok", "No grade for an LMS failed in the last 7 days.")

    detail = "Token endpoint rejected request (400) for Student one."
    for name in ("one", "two"):
        _score_job(line_item, name, error_code="auth_failed", error_detail=detail)
    _score_job(line_item, "three", error_code="hung_timeout")
    _score_job(line_item, "four", error_code="Bearer SECRET")
    _score_job(
        line_item, "old", error_code="old_failure", finished_at=now - timedelta(days=7, minutes=1)
    )
    _score_job(line_item, "sent", status=AgsScoreJob.Status.SUCCEEDED)
    _score_job(line_item, "skipped", status=AgsScoreJob.Status.SKIPPED, error_code="no_identity")

    [result] = check_failed_grades()

    assert result.level == "warn"
    assert result.page == result.command
    assert result.page.startswith(
        "4 grade(s) for an LMS failed in the last 7 days, with these error codes: "
        "auth_failed (2), hung_timeout (1), unknown (1)."
    )
    assert "LTI > Ags score jobs" in result.page
    assert "docs/install/open-edx-tutor.md" in result.page
    for private in ("Student", "one.", "SECRET", "Chess"):
        assert private not in result.page


# --- Connectors ---


def _connector(url: str, kind: str = "openedx") -> Connector:
    """Create an enabled connector whose LMS answers at ``url``."""
    return Connector.objects.create(
        kind=kind,
        name="Campus LMS",
        base_url="https://lms.example.edu",
        internal_base_url=url,
        client_id="engage",
        client_secret_env="TEST_HEALTH_SECRET",
    )


@pytest.mark.parametrize("retry", [True, False], ids=["command", "page"])
def test_a_connector_is_tested_with_the_secret_that_is_stored_now(
    retry: bool, monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., LocalServer]
) -> None:
    """A token from before a wrong secret was typed in must not make the connector look fine."""
    cache.clear()
    good = "Basic " + base64.b64encode(b"engage:good").decode()
    server = local_server()
    issued = itertools.count(1)

    def respond(request: RecordedRequest) -> StubResponse:
        if not request.path.startswith("/oauth2/access_token"):
            return StubResponse(200, body=b'{"results": []}')
        if request.headers["authorization"] != good:
            return StubResponse(401, body=b"{}")
        kind = "JWT" if b"token_type=jwt" in request.body else "Bearer"
        token = {"access_token": f"t{next(issued)}", "expires_in": 36000, "token_type": kind}
        return StubResponse(200, body=json.dumps(token).encode())

    server.responder = respond
    connector = _connector(f"http://127.0.0.1:{server.port}")
    monkeypatch.setenv("TEST_HEALTH_SECRET", "good")
    # A roster sync that runs now has these tokens in the shared cache.
    sync = get_connector_adapter(connector)
    assert isinstance(sync, OpenEdxConnectorAdapter)
    used = [sync.client.get_access_token(kind, sync.get_token) for kind in ("bearer", "jwt")]

    assert _probe_of(check_connectors(network=True, retry=retry)).level == "ok"

    monkeypatch.setenv("TEST_HEALTH_SECRET", "wrong")
    result = _probe_of(check_connectors(network=True, retry=retry))
    assert result.level == "warn"
    assert "does not accept its credentials" in result.page
    # The sync goes on with its own tokens.
    kept = [sync.client.get_access_token(kind, sync.get_token) for kind in ("bearer", "jwt")]
    assert kept == used


@pytest.mark.parametrize("retry", [True, False], ids=["command", "page"])
@pytest.mark.parametrize("kind", ["canvas", "moodle"])
def test_a_check_reads_one_page_of_a_list_that_never_ends(
    kind: str,
    retry: bool,
    monkeypatch: pytest.MonkeyPatch,
    local_server: Callable[..., LocalServer],
) -> None:
    """The time limit of a connection check is looked at between tests, not between pages."""
    monkeypatch.setenv("TEST_HEALTH_SECRET", "good")
    server = local_server()
    url = f"http://127.0.0.1:{server.port}"
    lists = []

    def respond(request: RecordedRequest) -> StubResponse:
        if kind == "moodle" and b"search_cohorts" not in request.body:
            return StubResponse(200, body=b'{"courses": []}')
        lists.append(request)
        if kind == "moodle":
            return StubResponse(200, body=json.dumps({"cohorts": [{}] * 1000}).encode())
        # A page without a row and with a link to more is a normal answer of Canvas.
        link = f'<{url}/api/v1/accounts/1/courses?page={len(lists)}>; rel="next"'
        return StubResponse(200, body=b"[]", headers={"Link": link} if len(lists) < 9 else {})

    server.responder = respond
    _connector(url, kind)

    result = _probe_of(check_connectors(network=True, retry=retry))

    assert len(lists) == 1
    assert result.level == ("ok" if kind == "canvas" else "warn")
