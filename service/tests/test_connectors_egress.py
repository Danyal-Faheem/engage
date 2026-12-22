"""Which addresses and schemes each LMS connector may reach, over real sockets where possible."""

from __future__ import annotations

import dataclasses
import io
import json
import logging
import re
import socket
from collections.abc import Callable
from typing import Any
from unittest import mock

import pytest
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from engage import http_guard
from engage.connectors.adapters import get_adapter
from engage.connectors.http import ConnectorHttpClient, ConnectorHttpError
from engage.connectors.models import Connector, Course, SyncJob
from engage.connectors.services import sync_course
from engage.http_guard import MAX_URL_LENGTH
from engage.identity.models import LoginProvider
from local_server import LocalServer, RecordedRequest, StubResponse

SECRET = "connector-secret-0042"  # noqa: S105 - not a real secret
PUBLIC_V4 = "93.184.216.34"
KINDS = [Connector.Kind.OPENEDX, Connector.Kind.MOODLE, Connector.Kind.CANVAS]
PRIVATE_HINT = "The LMS address is private. Set the internal URL on this connector."
PLAIN_HTTP_HINT = "The LMS URL uses plain HTTP."
REDIRECT_HINT = "The LMS answered with a redirect"
TRANSPORT_HINT = (
    "Engage got no complete answer from the LMS. Check that the Engage server can reach it "
    "directly, because proxy settings are ignored."
)

MakeConnector = Callable[..., Connector]


@pytest.fixture(autouse=True)
def _production(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run without the development switches, without backoff sleeps and without cached tokens."""
    settings.DEBUG = False
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = False
    monkeypatch.setenv("TEST_EGRESS_SECRET", SECRET)
    monkeypatch.setattr("engage.connectors.http.time.sleep", lambda _seconds: None)
    cache.clear()


@pytest.fixture
def make_connector(db: Any) -> MakeConnector:
    """Return a factory for connectors of any kind with a chosen base and internal URL."""

    def make(kind: str, base_url: str, internal_base_url: str = "") -> Connector:
        provider = LoginProvider.objects.create(
            kind=kind,
            name=f"{kind} login",
            base_url="https://lms.example.edu",
            client_id="login-client",
            client_secret_env="TEST_EGRESS_SECRET",
        )
        return Connector.objects.create(
            kind=kind,
            name=f"{kind} connector",
            login_provider=provider,
            base_url=base_url,
            internal_base_url=internal_base_url,
            client_id="connector-client",
            client_secret_env="TEST_EGRESS_SECRET",
        )

    return make


def _resolve_to(monkeypatch: pytest.MonkeyPatch, address: str) -> mock.Mock:
    """Make every host name resolve to one address and return the resolver mock."""
    real = socket.getaddrinfo

    def resolve(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        if host == "127.0.0.1":  # urllib3 dialling the vetted address of a local server
            return real(host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    stub = mock.Mock(side_effect=resolve)
    monkeypatch.setattr(http_guard.socket, "getaddrinfo", stub)
    return stub


def _lms(request: RecordedRequest) -> StubResponse:
    """Answer like a small LMS of any of the three kinds."""
    path = request.path.split("?")[0]
    if path == "/oauth2/access_token":
        token_type = "JWT" if b"token_type=jwt" in request.body else "Bearer"
        body: Any = {"access_token": "t", "token_type": token_type, "expires_in": 3600}
    elif path == "/webservice/rest/server.php":
        body = {"courses": [{"id": 2, "fullname": "Intro", "shortname": "CS101"}]}
    else:
        body = {"id": 2, "name": "Intro"}
    return StubResponse(200, body=json.dumps(body).encode())


@pytest.mark.parametrize("kind", KINDS)
def test_public_url_with_a_private_address_is_refused(
    kind: str, make_connector: MakeConnector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A public https name that resolves to a private address is refused without a connection."""
    resolver = _resolve_to(monkeypatch, "10.0.0.5")
    adapter = get_adapter(make_connector(kind, "https://lms.example.edu"))
    with (
        mock.patch("engage.http_guard._connection_pool") as pool,
        pytest.raises(ConnectorHttpError) as error,
    ):
        adapter.get_course("2")
    assert error.value.error_code == "forbidden"
    assert error.value.message.startswith(PRIVATE_HINT)
    assert error.value.detail().startswith(PRIVATE_HINT)
    assert pool.call_count == 0
    assert resolver.call_count == 1


def test_internal_url_with_a_link_local_address_is_refused_with_its_own_reason(
    make_connector: MakeConnector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An internal URL cannot reach a cloud metadata service, and the hint does not suggest one."""
    _resolve_to(monkeypatch, "169.254.169.254")
    connector = make_connector(Connector.Kind.OPENEDX, "https://lms.example.edu", "http://lms:8000")
    with (
        mock.patch("engage.http_guard._connection_pool") as pool,
        pytest.raises(ConnectorHttpError) as error,
    ):
        get_adapter(connector).get_course("2")
    assert error.value.error_code == "forbidden"
    assert error.value.detail().startswith("The internal URL has a link-local address")
    assert pool.call_count == 0


@pytest.mark.parametrize("kind", KINDS)
def test_internal_url_may_be_private_and_plain_http(
    kind: str, make_connector: MakeConnector, local_server: Callable[..., LocalServer]
) -> None:
    """The configured internal URL is reached on loopback over http."""
    server = local_server()
    server.responder = _lms
    internal = f"http://127.0.0.1:{server.port}"
    course = get_adapter(make_connector(kind, "https://lms.example.edu", internal)).get_course("2")
    assert course is not None
    assert course.title == "Intro"
    assert {request.headers["host"] for request in server.requests} == {f"127.0.0.1:{server.port}"}


@pytest.mark.parametrize(
    ("kind", "hint"),
    [
        (Connector.Kind.OPENEDX, PRIVATE_HINT),
        (Connector.Kind.MOODLE, PLAIN_HTTP_HINT),
        (Connector.Kind.CANVAS, PLAIN_HTTP_HINT),
    ],
)
def test_the_same_server_as_base_url_is_refused(
    kind: str, hint: str, make_connector: MakeConnector, local_server: Callable[..., LocalServer]
) -> None:
    """A private http base URL gets no request, and the reason names what is wrong with it."""
    server = local_server()
    server.responder = _lms
    adapter = get_adapter(make_connector(kind, f"http://127.0.0.1:{server.port}"))
    with pytest.raises(ConnectorHttpError) as error:
        adapter.get_course("2")
    assert error.value.error_code == "forbidden"
    assert error.value.message.startswith(hint)
    assert server.requests == []
    assert any(hint in finding for finding in adapter.check())


@pytest.mark.parametrize("kind", KINDS)
def test_redirect_from_the_internal_url_is_refused(
    kind: str, make_connector: MakeConnector, local_server: Callable[..., LocalServer]
) -> None:
    """A redirect is refused on the first answer, and its target is not stored."""
    server = local_server()
    server.responder = lambda _request: StubResponse(
        302, headers={"Location": "http://169.254.169.254/latest/"}
    )
    internal = f"http://127.0.0.1:{server.port}"
    adapter = get_adapter(make_connector(kind, "https://lms.example.edu", internal))
    with pytest.raises(ConnectorHttpError) as error:
        adapter.get_course("2")
    assert error.value.error_code == "upstream_error"
    assert error.value.message.startswith(REDIRECT_HINT)
    assert "169.254" not in error.value.detail()
    assert len(server.requests) == 1


def test_http_open_edx_base_url_still_works(
    make_connector: MakeConnector,
    local_server: Callable[..., LocalServer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An Open edX site on plain http with a public address keeps syncing."""
    server = local_server()
    server.responder = _lms
    _resolve_to(monkeypatch, PUBLIC_V4)
    dialled: list[str] = []
    build_pool = http_guard._connection_pool

    def to_local_server(target: Any, address: str, timeout: Any, deadline: Any) -> Any:
        dialled.append(address)
        local = dataclasses.replace(target, port=server.port)
        return build_pool(local, "127.0.0.1", timeout, deadline)

    monkeypatch.setattr(http_guard, "_connection_pool", to_local_server)
    adapter = get_adapter(make_connector(Connector.Kind.OPENEDX, "http://lms.example.edu"))
    assert adapter.get_course("2") is not None
    assert set(dialled) == {PUBLIC_V4}
    assert {request.headers["host"] for request in server.requests} == {"lms.example.edu"}


@pytest.mark.parametrize("kind", [Connector.Kind.MOODLE, Connector.Kind.CANVAS])
def test_http_base_url_is_refused_for_the_other_kinds(
    kind: str, make_connector: MakeConnector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Moodle and Canvas tokens are never sent over plain http to a base URL."""
    _resolve_to(monkeypatch, PUBLIC_V4)
    with (
        mock.patch("engage.http_guard._connection_pool") as pool,
        pytest.raises(ConnectorHttpError) as error,
    ):
        get_adapter(make_connector(kind, "http://lms.example.edu")).get_course("2")
    assert error.value.message.startswith(PLAIN_HTTP_HINT)
    assert pool.call_count == 0


@pytest.mark.parametrize(
    "url",
    [
        "http://lms:8000.evil.example/api",
        "http://lms.evil.example:8000/api",
        "http://lms:8000@evil.example/api",
        "http://lms:8001/api",
        "http://lms.:8000/api",
        "https://lms:8000/api",
        "http://169.254.169.254/api",
        "http://[::ffff:10.0.0.5]/api",
        "https://lms.example.edu.evil.example/api",
    ],
)
@pytest.mark.parametrize("kind", KINDS)
def test_absolute_url_on_another_host_is_refused_before_a_lookup(
    kind: str, url: str, make_connector: MakeConnector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link the LMS returned cannot leave the connector's own two origins."""
    resolver = _resolve_to(monkeypatch, "10.0.0.5")
    client = ConnectorHttpClient(
        make_connector(kind, "https://lms.example.edu", "http://lms:8000"),
        (("GET", re.compile(r"/api")),),
        token_fetcher=mock.Mock(side_effect=AssertionError("no token for a refused URL")),
    )
    with pytest.raises(ConnectorHttpError) as error:
        client.get(url)
    assert error.value.error_code == "forbidden"
    assert resolver.call_count == 0


@pytest.mark.parametrize("kind", [Connector.Kind.OPENEDX, Connector.Kind.CANVAS])
def test_paging_link_to_another_host_is_refused(
    kind: str, make_connector: MakeConnector, local_server: Callable[..., LocalServer]
) -> None:
    """The second page is not requested when its link points at another server."""
    server, other = local_server(), local_server()
    link = f"http://127.0.0.1:{other.port}/api/courses/v1/courses/?page=2"

    def first_page(request: RecordedRequest) -> StubResponse:
        if request.path == "/oauth2/access_token":
            return _lms(request)
        if kind == Connector.Kind.CANVAS:
            return StubResponse(
                200,
                body=b'[{"id": 2, "name": "Intro"}]',
                headers={"Link": f'<{link}>; rel="next"'},
            )
        page = {"results": [{"id": "2", "name": "Intro"}], "next": link}
        return StubResponse(200, body=json.dumps(page).encode())

    server.responder = first_page
    internal = f"http://127.0.0.1:{server.port}"
    adapter = get_adapter(make_connector(kind, "https://lms.example.edu", internal))
    with pytest.raises(ConnectorHttpError) as error:
        list(adapter.iter_courses())
    assert error.value.error_code == "forbidden"
    assert other.requests == []


@pytest.mark.parametrize("kind", KINDS)
def test_private_https_lms_works_with_the_same_url_as_internal(
    kind: str,
    make_connector: MakeConnector,
    local_server: Callable[..., LocalServer],
    self_signed_cert: Callable[..., tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The advice in the error works: the base URL again as internal URL, with a private CA."""
    cert, key = self_signed_cert("lms.campus.example")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", cert)
    server = local_server((cert, key))
    server.responder = _lms
    _resolve_to(monkeypatch, "127.0.0.1")
    url = f"https://lms.campus.example:{server.port}"
    connector = make_connector(kind, url)
    with pytest.raises(ConnectorHttpError) as error:
        get_adapter(connector).get_course("2")
    assert error.value.message.startswith(PRIVATE_HINT)

    connector.internal_base_url = url
    connector.full_clean()
    connector.save()
    assert get_adapter(connector).get_course("2") is not None
    assert set(server.server_names) == {"lms.campus.example"}


def test_url_with_credentials_is_refused_with_its_own_reason(make_connector: MakeConnector) -> None:
    """A user name in the internal URL is neither reported as plain HTTP nor repeated."""
    connector = make_connector(
        Connector.Kind.OPENEDX, "https://lms.example.edu", "http://ops:hunter2@lms:8000"
    )
    with pytest.raises(ConnectorHttpError) as error:
        get_adapter(connector).get_course("2")
    assert error.value.message.startswith("The LMS URL is not usable.")
    assert "hunter2" not in f"{error.value} {error.value.detail()}"


def test_transport_failure_names_the_transport_error(make_connector: MakeConnector) -> None:
    """A closed port is reported with the urllib3 class, not only as a guard failure."""
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    connector = make_connector(
        Connector.Kind.MOODLE, "https://lms.example.edu", f"http://127.0.0.1:{port}"
    )
    with pytest.raises(ConnectorHttpError) as error:
        get_adapter(connector).get_course("2")
    assert error.value.error_code == "upstream_error"
    assert error.value.detail() == (
        f"{TRANSPORT_HINT} POST /webservice/rest/server.php (NewConnectionError)"
    )


@pytest.mark.parametrize(
    ("reason", "hint"),
    [
        (http_guard.REASON_TRANSPORT, "Engage got no complete answer from the LMS."),
        (http_guard.REASON_UNRESOLVABLE, "The LMS host name does not resolve"),
        ("a reason added later", "Engage got no complete answer from the LMS."),
    ],
)
def test_unreachable_lms_mentions_that_proxies_are_ignored(
    reason: str, hint: str, make_connector: MakeConnector
) -> None:
    """A site behind a proxy learns why its sync stopped, also when the deadline cut it off."""
    adapter = get_adapter(make_connector(Connector.Kind.MOODLE, "https://lms.example.edu"))
    with (
        mock.patch(
            "engage.connectors.http.guarded_request", side_effect=http_guard.GuardError(reason)
        ),
        pytest.raises(ConnectorHttpError) as error,
    ):
        adapter.get_course("2")
    assert error.value.error_code == "upstream_error"
    assert error.value.detail().startswith(hint)
    assert "roxy settings are ignored" in error.value.detail()


def test_sync_job_row_says_what_to_do(
    make_connector: MakeConnector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stored job detail carries the advice and neither a URL nor a secret."""
    _resolve_to(monkeypatch, "10.0.0.5")
    connector = make_connector(Connector.Kind.OPENEDX, "https://lms.example.edu")
    course = Course.objects.create(
        connector=connector, external_id="course-v1:Org+CS101+2026", tracked=True
    )
    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        reason=SyncJob.Reason.MANUAL,
        status=SyncJob.Status.RUNNING,
        claimed_at=timezone.now(),
    )
    sync_course(job)
    job.refresh_from_db()
    assert job.error_code == "forbidden"
    assert job.error_detail == (
        f"{PRIVATE_HINT} It can be the same as the base URL. POST /oauth2/access_token (GuardError)"
    )


def test_username_lookups_stay_under_the_url_limit(
    make_connector: MakeConnector, local_server: Callable[..., LocalServer]
) -> None:
    """Usernames outside ASCII are split over more requests instead of failing the sync."""
    usernames = [f"طالب_علم_کا_نام_{index:02}" for index in range(60)] + ["x" * 30] * 60
    server = local_server()

    def accounts(request: RecordedRequest) -> StubResponse:
        if request.path == "/oauth2/access_token":
            return _lms(request)
        names = http_guard.urllib.parse.parse_qs(request.path.split("?")[1])["username"][0]
        rows = [{"username": name, "id": f"id-{name}"} for name in names.split(",")]
        return StubResponse(200, body=json.dumps(rows).encode())

    server.responder = accounts
    internal = f"http://127.0.0.1:{server.port}"
    adapter = get_adapter(
        make_connector(Connector.Kind.OPENEDX, "https://lms.example.edu", internal)
    )
    assert adapter.resolve_user_ids(usernames) == {name: f"id-{name}" for name in usernames}
    lookups = [request.path for request in server.requests if "username=" in request.path]
    assert len(lookups) > 3
    assert all(len(internal + path) < MAX_URL_LENGTH for path in lookups)


@pytest.mark.parametrize("kind", [Connector.Kind.CANVAS, Connector.Kind.OPENEDX])
def test_malformed_secret_never_reaches_the_doctor_the_log_or_the_job(
    kind: str,
    make_connector: MakeConnector,
    local_server: Callable[..., LocalServer],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A secret, or a token from the LMS, that ends in a line break is reported by its fault."""
    server = local_server()
    issued = {"access_token": "SENSITIVE-0042\r\n", "token_type": "JWT", "expires_in": 3600}
    server.responder = lambda _request: StubResponse(200, body=json.dumps(issued).encode())
    if kind == Connector.Kind.CANVAS:
        monkeypatch.setenv("TEST_EGRESS_SECRET", "SENSITIVE-0042\n")
    connector = make_connector(kind, "https://lms.example.edu", f"http://127.0.0.1:{server.port}")
    if kind == Connector.Kind.OPENEDX:
        # The bearer token comes first in the check, and this LMS only issues JWTs.
        monkeypatch.setattr(
            "engage.connectors.adapters.openedx.OpenEdxConnectorAdapter.get_token",
            lambda _self, _token_type: (issued["access_token"], 3600),
        )
    course = Course.objects.create(connector=connector, external_id="2", title="Intro")
    now = timezone.now()
    job = SyncJob.objects.create(
        connector=connector,
        course=course,
        status=SyncJob.Status.RUNNING,
        claimed_at=now,
        not_before=now,
    )

    with caplog.at_level(logging.DEBUG):
        sync_course(job)
        output = io.StringIO()
        try:
            call_command("engage_doctor", stdout=output, stderr=output)
        except CommandError:
            pass  # this test database has other findings

    job.refresh_from_db()
    assert job.error_code == "auth_failed"
    assert job.error_detail.startswith("The connector's secret, or the token the LMS issued")
    assert "line break" in output.getvalue()
    logged = "".join(logging.Formatter().format(record) for record in caplog.records)
    assert "SENSITIVE" not in f"{job.error_detail}{output.getvalue()}{logged}"


@pytest.mark.parametrize("kind", KINDS)
def test_connector_that_names_an_engage_secret_sends_nothing_and_says_why(
    kind: str,
    make_connector: MakeConnector,
    local_server: Callable[..., LocalServer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A row saved before the name was refused fails its sync, and the doctor names the fault."""
    monkeypatch.setenv("ENGAGE_SECRETS_KEY", "SENSITIVE-0042")
    server = local_server()
    server.responder = _lms
    connector = make_connector(kind, "https://lms.example.edu", f"http://127.0.0.1:{server.port}")
    connector.client_secret_env = "ENGAGE_SECRETS_KEY"
    connector.save()

    with pytest.raises(ConnectorHttpError) as error:
        get_adapter(connector).get_course("2")
    assert error.value.error_code == "auth_failed"
    assert "one of Engage's own settings" in error.value.detail()

    output = io.StringIO()
    try:
        call_command("engage_doctor", stdout=output, stderr=output, skip_network=True)
    except CommandError:
        pass  # the doctor fails on this row
    assert "'ENGAGE_SECRETS_KEY' is one of Engage's own settings" in output.getvalue()
    assert "SENSITIVE" not in output.getvalue()
    assert server.requests == []


@pytest.mark.django_db
def test_doctor_names_an_unexpected_exception_without_its_text(
    make_connector: MakeConnector,
) -> None:
    """The text of an exception nobody planned for can hold a secret, so only its class shows."""
    make_connector(Connector.Kind.CANVAS, "https://lms.example.edu")
    output = io.StringIO()
    failure = RuntimeError("header b'Bearer SENSITIVE-0042'")
    with mock.patch(
        "engage.connectors.adapters.canvas.CanvasConnectorAdapter.check", side_effect=failure
    ):
        try:
            call_command("engage_doctor", stdout=output, stderr=output)
        except CommandError:
            pass  # this test database has other findings
    assert "upstream probe failed: RuntimeError" in output.getvalue()
    assert "SENSITIVE" not in output.getvalue()


@pytest.mark.django_db
def test_open_edx_check_names_an_unexpected_exception_without_its_text(
    make_connector: MakeConnector,
) -> None:
    """The Open edX check reports the class of an exception nobody planned for."""
    adapter = get_adapter(make_connector(Connector.Kind.OPENEDX, "https://lms.example.edu"))
    failure = RuntimeError("header b'JWT SENSITIVE-0042'")
    client = "engage.connectors.http.ConnectorHttpClient"
    with mock.patch(f"{client}.get_access_token", side_effect=failure):
        assert adapter.check() == ["OAuth2 authentication failed (bearer): RuntimeError"]
    with (
        mock.patch(f"{client}.get_access_token", return_value="t"),
        mock.patch(f"{client}.get", side_effect=failure),
    ):
        assert adapter.check() == ["Courses API check failed: RuntimeError"]
