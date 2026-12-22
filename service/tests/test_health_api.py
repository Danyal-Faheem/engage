"""The setup page API: who may use it, what it may never show, and its limits."""

from __future__ import annotations

import json
import socket
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.db import DatabaseError, IntegrityError, connection, models, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.connectors.models import Connector, Course, SyncJob
from engage.events.models import Event
from engage.health import services
from engage.health.models import HealthCheckRun, SetupAcknowledgement
from engage.health.results import CheckResult
from engage.health.services import Check, all_checks, local_check_rows
from engage.identity.models import LoginProvider, SAMLProviderConfig
from engage.integrations.models import ApiScope
from engage.integrations.services import issue_api_token
from engage.jobs.models import Job
from engage.jobs.services import process_next_job
from engage.lti.models import (
    AgsScoreJob,
    EventLineItem,
    LTIContext,
    LTIDeployment,
    LTIRegistration,
    ToolKey,
)
from engage.lti.tool_keys import rotate_tool_key
from engage.notifications.models import OutboundEmail
from engage.organizations.models import Organization
from local_server import LocalServer, StubResponse

pytestmark = pytest.mark.django_db

SETUP = "/api/v1/staff/setup/"
ACKNOWLEDGE = f"{SETUP}acknowledge/"
NETWORK_CHECKS = f"{SETUP}network-checks/"
TEST_EMAIL = f"{SETUP}test-email/"
ENDPOINTS = [
    ("get", SETUP),
    ("post", ACKNOWLEDGE),
    ("delete", f"{ACKNOWLEDGE}backups/"),
    ("post", NETWORK_CHECKS),
    ("post", TEST_EMAIL),
]
SECRET = "INVENTED-SECRET-0042"


@pytest.fixture
def staff() -> User:
    """Return a staff member with an email address."""
    return User.objects.create(display_name="Staff", email="staff@example.edu", is_staff=True)


@pytest.fixture
def client(staff: User) -> APIClient:
    """Return a client signed in as staff."""
    client = APIClient()
    client.force_login(staff)
    return client


# --- Who may use it ---


@pytest.mark.parametrize("debug", [False, True])
@pytest.mark.parametrize(("method", "path"), ENDPOINTS)
def test_only_campus_staff_may_use_the_setup_page(
    method: str, path: str, debug: bool, settings: Any
) -> None:
    """Students and visitors are refused, in debug mode too, and nothing happens."""
    settings.DEBUG = debug
    student = APIClient()
    student.force_login(User.objects.create(display_name="Student", email="s@example.edu"))

    for caller in (student, APIClient()):
        response = getattr(caller, method)(path, {"key": "backups"}, format="json")
        assert response.status_code == 403

    assert not SetupAcknowledgement.objects.exists()
    assert not OutboundEmail.objects.exists()
    assert not HealthCheckRun.objects.exists()


@pytest.mark.parametrize(("method", "path"), ENDPOINTS)
def test_an_api_token_of_a_staff_member_does_not_open_the_setup_page(
    method: str, path: str, staff: User
) -> None:
    """A token reads public events and clubs, whoever made it."""
    raw_token = issue_api_token(staff, name="Site", scopes=[ApiScope.READ_EVENTS])[1]
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw_token}")

    assert getattr(client, method)(path, {"key": "backups"}, format="json").status_code == 403


# --- What it shows ---


def test_the_page_shows_every_check_that_the_command_runs(client: APIClient) -> None:
    """The findings are those of the shared checks, with a link to the docs for each."""
    response = client.get(SETUP)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"generated_at", "checks", "checklist", "latest_network_run"}
    assert body["latest_network_run"] is None
    expected = [(check.id, result.page) for check, result in services.run_checks(network=False)]
    assert [(row["check"], row["message"]) for row in body["checks"]] == expected
    for row in [*body["checks"], *body["checklist"]]:
        assert row["doc_url"].startswith("https://github.com/Danyal-Faheem/engage/blob/")
    manual = {item["key"] for item in body["checklist"] if item["manual"]}
    assert manual == {"backups", "privacy_notice", "accessibility_statement"}


def test_the_page_still_loads_without_the_cache_table(client: APIClient, settings: Any) -> None:
    """A missing cache table is one of the problems that the page has to report."""
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": "no_such_table",
        }
    }

    response = client.get(SETUP)

    assert response.status_code == 200
    [row] = [row for row in response.json()["checks"] if row["check"] == "cache_table"]
    assert row["level"] == "fail"
    assert "no_such_table" not in row["message"]


def test_the_page_still_loads_before_its_own_migration(
    client: APIClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After an upgrade without migrations, the page must be able to say so."""
    for model in (HealthCheckRun, SetupAcknowledgement):
        monkeypatch.setattr(model._meta, "db_table", "no_such_table")

    response = client.get(SETUP)

    assert response.status_code == 200
    assert response.json()["latest_network_run"] is None
    states = {item["key"]: item["state"] for item in response.json()["checklist"]}
    assert states["backups"] == "unknown"
    assert states["clubs"] == "todo"


def _text_fields(row: models.Model) -> Iterator[models.Field[Any, Any]]:
    """Yield the fields of a row that can hold free text."""
    for field in row._meta.concrete_fields:
        if isinstance(field, models.CharField | models.TextField) and not field.choices:
            yield field


@pytest.fixture
def install(settings: Any, monkeypatch: pytest.MonkeyPatch) -> list[models.Model]:
    """Fill every table that a check reads, and return the rows."""
    settings.DEBUG = False
    settings.ENGAGE_TIME_ZONE = ""  # so that the time zones of the events are read
    monkeypatch.setenv("TEST_HEALTH_SECRET", SECRET)
    now = timezone.now()
    registration = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="engage",
        auth_login_url="https://lms.example.edu/auth",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
    )
    common = {"client_id": "engage", "client_secret_env": "TEST_HEALTH_SECRET"}
    login = LoginProvider.objects.create(
        kind="openedx", name="LMS", base_url="https://lms.example.edu", **common
    )
    oidc = LoginProvider.objects.create(
        kind="oidc", name="OIDC", issuer="https://id.example.edu", **common
    )
    saml = LoginProvider.objects.create(kind="saml", name="SAML")
    saml_config = SAMLProviderConfig.objects.create(
        provider=saml,
        idp_entity_id="https://idp.example.edu",
        idp_sso_url="https://idp.example.edu/sso",
        authn_requests_signed=True,
        want_assertions_signed=True,
    )
    connector = Connector.objects.create(
        kind="openedx",
        name="Open edX",
        base_url="https://lms.example.edu",
        login_provider=login,
        **common,
    )
    nrps = Connector.objects.create(kind="lti_nrps", name="NRPS", registration=registration)
    course = Course.objects.create(connector=connector, external_id="course-1", title="Course")
    failed_sync = SyncJob.objects.create(
        connector=connector, course=course, reason="schedule", status="failed", attempts=5
    )
    late_sync = SyncJob.objects.create(
        connector=connector, reason="schedule", not_before=now - timedelta(days=9)
    )
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="1")
    officer = User.objects.create(display_name="Officer")
    event = Event.objects.create(
        organization=Organization.objects.create(name="Chess", slug="chess"),
        title="Chess night",
        creator=officer,
        starts_at=now,
        ends_at=now + timedelta(hours=1),
    )
    line_item = EventLineItem.objects.create(
        event=event,
        context=LTIContext.objects.create(deployment=deployment, context_id="course"),
        resource_id="engage:event:1",
    )
    grade = AgsScoreJob.objects.create(
        line_item=line_item,
        user=officer,
        target_state="present",
        event_timestamp=now,
        status="failed",
        finished_at=now,
    )
    key = ToolKey.objects.create(
        kid="kid-1", private_key_encrypted="not-encrypted", public_jwk={}, is_active=True
    )
    return [
        registration,
        login,
        oidc,
        saml,
        saml_config,
        connector,
        nrps,
        course,
        failed_sync,
        late_sync,
        deployment,
        event,
        line_item,
        grade,
        key,
    ]


# These are there to be read: the name of a provider or a connector, the LMS's course key, and the
# time zone that most events use.
SHOWN_ON_PURPOSE = {
    ("Event", "timezone"),
    ("LoginProvider", "name"),
    ("Connector", "name"),
    ("Course", "external_id"),
}


def test_no_text_of_a_row_reaches_the_page(client: APIClient, install: list[models.Model]) -> None:
    """Each text field of each row in turn holds an invented secret, and none is shown."""
    shown = set()
    tried = 0
    for row in install:
        for field in _text_fields(row):
            table = type(row)._base_manager.filter(pk=row.pk)
            before = table.values_list(field.attname, flat=True).get()
            for value in (SECRET, f"https://user:{SECRET}@{SECRET}.internal/{SECRET}"):
                if field.max_length and len(value) > field.max_length:
                    continue
                try:
                    with transaction.atomic():
                        table.update(**{field.attname: value})
                except IntegrityError:
                    continue  # the database refuses such a row
                tried += 1
                response = client.get(SETUP)
                assert response.status_code == 200
                if SECRET.lower() in response.content.decode().lower():
                    shown.add((type(row).__name__, field.name))
            table.update(**{field.attname: before})
    assert tried > 80
    assert shown == SHOWN_ON_PURPOSE


def test_no_setting_reaches_the_page(
    install: list[models.Model], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each setting that is text or a list in turn holds an invented secret."""
    names = [
        name
        for name in dir(django_settings)
        if name.isupper() and isinstance(getattr(django_settings, name), str | list | tuple)
    ]
    assert {
        "SECRET_KEY",
        "EMAIL_HOST_PASSWORD",
        "DEFAULT_FROM_EMAIL",
        "ENGAGE_SECRETS_KEYS",
        "ENGAGE_VAPID_PRIVATE_KEY",
        "ALLOWED_HOSTS",
    } <= set(names)
    shown = set()
    for name in names:
        is_text = isinstance(getattr(django_settings, name), str)
        for value in (SECRET, f"https://user:{SECRET}@engage.example.edu/{SECRET}"):
            with monkeypatch.context() as patch:
                patch.setattr(django_settings, name, value if is_text else [value])
                if SECRET in json.dumps([local_check_rows(), services.doc_url("a.md")]):
                    shown.add(name)
    # Django's own TIME_ZONE follows ENGAGE_TIME_ZONE, and only the second one is shown.
    assert shown == {"ENGAGE_TIME_ZONE"}


def test_no_connection_setting_or_proxy_reaches_the_page(
    install: list[models.Model], settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The settings that hold credentials inside a dictionary, and the proxy variables."""
    url = f"redis://user:{SECRET}@{SECRET}.internal:6379/0"
    for backend in (
        "django.core.cache.backends.redis.RedisCache",
        "django.core.cache.backends.db.DatabaseCache",
        "django.core.cache.backends.filebased.FileBasedCache",
    ):
        settings.CACHES = {"default": {"BACKEND": backend, "LOCATION": url}}
        assert SECRET not in json.dumps(local_check_rows())
    for backend in (
        "whitenoise.storage.CompressedManifestStaticFilesStorage",
        "storages.backends.s3.S3Storage",
    ):
        settings.STORAGES = {
            name: {"BACKEND": backend, "OPTIONS": {"secret_key": SECRET, "bucket_name": SECRET}}
            for name in ("default", "staticfiles")
        }
        assert SECRET not in json.dumps(local_check_rows())
    for key in ("NAME", "USER", "PASSWORD", "HOST"):
        monkeypatch.setitem(connection.settings_dict, key, SECRET)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, f"http://user:{SECRET}@{SECRET}.internal:3128")

    rows = local_check_rows()

    assert any("HTTPS_PROXY" in row["message"] for row in rows)
    assert SECRET not in json.dumps(rows)


@pytest.mark.parametrize("error", [RuntimeError, DatabaseError])
def test_the_text_of_an_exception_never_reaches_the_page(
    error: type[Exception], client: APIClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every check breaks with a secret in the exception. The page names each one, and no more."""

    def broken() -> Iterator[CheckResult]:
        raise error(f"could not connect to db.internal as engage: {SECRET}")
        yield

    def broken_checks(**kwargs: Any) -> tuple[Check, ...]:
        return tuple(replace(check, run=broken) for check in all_checks(**kwargs)[1:])

    monkeypatch.setattr(services, "all_checks", broken_checks)

    response = client.get(SETUP)

    assert response.status_code == 200
    rows = response.json()["checks"]
    assert len(rows) == len(all_checks(network=False)) - 1
    assert {row["level"] for row in rows} == {"fail"}
    for hidden in (SECRET, "db.internal", error.__name__):
        assert hidden not in response.content.decode()


def test_a_database_outage_is_described_without_the_server_or_the_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The page needs the database to load, so this reads the rows directly."""

    def refuse() -> None:
        raise DatabaseError(f'connection to "db.internal" failed for user "engage": {SECRET}')

    monkeypatch.setattr("engage.health.install_checks.connection.ensure_connection", refuse)

    rows = local_check_rows()

    assert (rows[0]["check"], rows[0]["level"]) == ("database", "fail")
    assert "db.internal" not in json.dumps(rows)
    assert SECRET not in json.dumps(rows)


# --- Connection checks ---


def _network_run(client: APIClient) -> dict[str, Any]:
    """Return the latest connection check as the page gets it."""
    return dict(client.get(SETUP).json()["latest_network_run"])


@pytest.fixture
def lms(
    install: list[models.Model], local_server: Callable[..., LocalServer], settings: Any
) -> LocalServer:
    """Point every row that a connection check reads at a server on this machine."""
    server = local_server()
    server.responder = lambda _request: StubResponse(200, body=b"{}")
    url = f"http://127.0.0.1:{server.port}"
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = settings.DEBUG = True  # for the OIDC provider
    LoginProvider.objects.filter(kind="openedx").update(internal_base_url=url)
    LoginProvider.objects.filter(kind="oidc").update(issuer=url)
    Connector.objects.filter(kind="openedx").update(internal_base_url=url)
    LTIRegistration.objects.update(trusted_internal_jwks_url=f"{url}/jwks")
    return server


def test_the_page_never_sends_a_request_itself(client: APIClient, lms: LocalServer) -> None:
    """Loading the page and asking for a check only touch the database."""
    client.get(SETUP)
    assert client.post(NETWORK_CHECKS).status_code == 202
    client.get(SETUP)

    assert lms.requests == []
    assert _network_run(client)["state"] == "waiting"


def test_a_connection_check_runs_in_the_worker(
    client: APIClient, staff: User, lms: LocalServer
) -> None:
    """The worker sends the requests once, stores the findings and drops the older run."""
    now = timezone.now()
    HealthCheckRun.objects.create(created_at=now - timedelta(days=1), finished_at=now)

    response = client.post(NETWORK_CHECKS, {"url": "http://169.254.169.254/"}, format="json")
    assert response.status_code == 202
    assert response.json()["state"] == "waiting"
    job = process_next_job("test")

    assert job is not None and job.status == Job.Status.SUCCEEDED
    run = HealthCheckRun.objects.get()
    assert run.requested_by == staff
    shown = _network_run(client)
    assert shown["state"] == "finished"
    assert [(row["check"], row["level"], row["message"]) for row in shown["results"]] == [
        ("sign_in", "ok", "The LMS of login provider 'LMS' can be reached."),
        ("sign_in", "ok", "The OIDC discovery address of login provider 'OIDC' can be reached."),
        ("lti_registrations", "ok", "The key set of LTI registration 'engage' can be reached."),
        # The signing key of this install cannot be read, and the LMS answers without a token.
        (
            "connectors",
            "warn",
            "Connector 'NRPS': the test of this connector found a problem. Run engage_doctor on "
            "the server for the details.",
        ),
        (
            "connectors",
            "warn",
            "Connector 'Open edX': the LMS does not accept its credentials. Run engage_doctor on "
            "the server for the details.",
        ),
    ]


def test_one_check_in_five_minutes_whoever_asks(client: APIClient, lms: LocalServer) -> None:
    """The limit is for the whole install, so staff cannot overload the LMS together."""
    colleague = APIClient()
    colleague.force_login(User.objects.create(display_name="Colleague", is_staff=True))
    assert client.post(NETWORK_CHECKS).status_code == 202

    response = colleague.post(NETWORK_CHECKS)

    assert response.status_code == 429
    assert 0 < int(response["Retry-After"]) <= 300
    assert HealthCheckRun.objects.count() == Job.objects.count() == 1

    HealthCheckRun.objects.update(created_at=timezone.now() - timedelta(minutes=5, seconds=1))
    Job.objects.update(dedupe_key="health.network_checks:earlier")
    assert colleague.post(NETWORK_CHECKS).status_code == 202


def test_two_people_who_ask_at_the_same_moment_start_one_check(
    client: APIClient, staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The queue accepts one job for the five minutes, and the second run is undone."""
    assert client.post(NETWORK_CHECKS).status_code == 202
    first = HealthCheckRun.objects.get()
    # The second request looked before the first one was saved.
    monkeypatch.setattr(HealthCheckRun.objects, "first", lambda: None)

    with pytest.raises(services.TooSoonError):
        services.request_network_checks(staff)

    assert list(HealthCheckRun.objects.all()) == [first]
    assert Job.objects.count() == 1


def test_a_worker_that_was_down_runs_only_the_newest_check(
    client: APIClient, staff: User, lms: LocalServer
) -> None:
    """A long outage does not end in a burst of requests to the LMS."""
    old = HealthCheckRun.objects.create(created_at=timezone.now() - timedelta(hours=1))
    services.request_network_checks(staff)

    services.run_network_checks({"run": old.pk})
    assert lms.requests == []

    process_next_job("test")
    assert lms.requests
    assert HealthCheckRun.objects.get().state == "finished"


def test_a_connector_asks_once_and_the_check_stops_in_time(
    client: APIClient, staff: User, lms: LocalServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow or failing LMS cannot hold the worker for long."""
    LoginProvider.objects.update(enabled=False)
    LTIRegistration.objects.update(enabled=False)
    lms.responder = lambda _request: StubResponse(503)
    monkeypatch.setattr("engage.health.lms_checks.QUICK_TIMEOUT", (1.0, 0.2))
    services.run_network_checks({"run": services.request_network_checks(staff).pk})
    assert len(lms.requests) == 1

    # A slow answer is given up on after the short time limit.
    HealthCheckRun.objects.all().delete()
    Job.objects.all().delete()
    lms.requests.clear()
    lms.responder = lambda _request: StubResponse(200, body=b"{}", delay=2.0)
    started = time.monotonic()
    services.run_network_checks({"run": services.request_network_checks(staff).pk})
    assert time.monotonic() - started < 1.5
    assert len(lms.requests) == 1

    HealthCheckRun.objects.all().delete()
    Job.objects.all().delete()
    monkeypatch.setattr(services, "NETWORK_RUN_SECONDS", 0)
    services.run_network_checks({"run": services.request_network_checks(staff).pk})

    assert len(lms.requests) == 1
    [row] = _network_run(client)["results"]
    assert row["level"] == "warn"
    assert "may have missed some connections" in row["message"]


def test_a_check_that_breaks_does_not_wait_forever(
    client: APIClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page says that the check stopped, without the text of the error."""

    def broken(**kwargs: Any) -> Iterator[Any]:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(services, "run_checks", broken)
    client.post(NETWORK_CHECKS)
    process_next_job("test")
    monkeypatch.undo()

    run = _network_run(client)
    assert run["state"] == "finished"
    assert [row["level"] for row in run["results"]] == ["fail"]
    assert SECRET not in json.dumps(run)


def test_a_roster_connector_is_not_said_to_be_tested(
    client: APIClient, install: list[models.Model]
) -> None:
    """The check of an LTI NRPS connector sends nothing, so the page must not claim an answer."""
    Connector.objects.exclude(kind="lti_nrps").update(enabled=False)
    LoginProvider.objects.update(enabled=False)
    ToolKey.objects.all().delete()
    rotate_tool_key()

    client.post(NETWORK_CHECKS)
    process_next_job("test")

    [row] = [row for row in _network_run(client)["results"] if row["check"] == "connectors"]
    assert (row["level"], row["message"]) == (
        "ok",
        "Connector 'NRPS': its settings are complete. Only a roster sync tests the connection.",
    )


@pytest.mark.parametrize("status", [200, 302, 401, 404, 503])
def test_nothing_that_the_lms_answers_reaches_the_page(
    status: int, client: APIClient, lms: LocalServer
) -> None:
    """An LMS, or whoever controls its address, cannot put text on the page."""
    answer = {name: SECRET for name in ("error", "errorcode", "message", "detail", "exception")}
    lms.responder = lambda _request: StubResponse(
        status,
        body=json.dumps({**answer, "access_token": SECRET, "token_type": SECRET}).encode(),
        headers={"Location": f"https://{SECRET}.example.edu/", "WWW-Authenticate": SECRET},
    )
    client.post(NETWORK_CHECKS)
    process_next_job("test")

    assert lms.requests
    assert len(_network_run(client)["results"]) == 5
    assert SECRET not in client.get(SETUP).content.decode()


def test_no_finding_of_an_adapter_is_repeated(
    client: APIClient, lms: LocalServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A finding only picks one of the fixed texts, whatever else it says."""
    findings = [f"{SECRET}: [auth_failed] {SECRET}", f"{SECRET} is new"]
    monkeypatch.setattr(
        "engage.connectors.adapters.openedx.OpenEdxConnectorAdapter.check", lambda _self: findings
    )
    client.post(NETWORK_CHECKS)
    process_next_job("test")

    messages = [row["message"] for row in _network_run(client)["results"]]
    assert any("does not accept its credentials" in message for message in messages)
    assert any("found a problem" in message for message in messages)
    assert SECRET not in json.dumps(messages)


def test_no_text_of_a_row_reaches_a_connection_check(
    install: list[models.Model], lms: LocalServer, staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As for the page itself, and here also the client ID that names an LTI registration."""

    def resolve(host: str, *args: Any, **kwargs: Any) -> Any:
        if host == "127.0.0.1":
            return lookup(host, *args, **kwargs)
        raise OSError("no lookups in tests")

    lookup = socket.getaddrinfo
    monkeypatch.setattr("engage.http_guard.socket.getaddrinfo", resolve)
    shown = set()
    for row in install:
        for field in _text_fields(row):
            table = type(row)._base_manager.filter(pk=row.pk)
            before = table.values_list(field.attname, flat=True).get()
            for value in (SECRET, f"https://user:{SECRET}@{SECRET}.internal/{SECRET}"):
                if field.max_length and len(value) > field.max_length:
                    continue
                try:
                    with transaction.atomic():
                        table.update(**{field.attname: value})
                except IntegrityError:
                    continue  # the database refuses such a row
                run = HealthCheckRun.objects.create(requested_by=staff)
                services.run_network_checks({"run": run.pk})
                run.refresh_from_db()
                assert run.results
                if SECRET.lower() in json.dumps(run.results).lower():
                    shown.add((type(row).__name__, field.name))
            table.update(**{field.attname: before})
    assert shown == {
        ("LoginProvider", "name"),
        ("Connector", "name"),
        ("LTIRegistration", "client_id"),
    }


def test_a_run_from_before_a_clock_correction_blocks_nothing(
    client: APIClient, staff: User, lms: LocalServer
) -> None:
    """A run dated in the future is not recent, and the new run takes its place."""
    HealthCheckRun.objects.create(
        created_at=timezone.now() + timedelta(days=1), finished_at=timezone.now()
    )

    assert client.post(NETWORK_CHECKS).status_code == 202
    assert _network_run(client)["state"] == "waiting"
    process_next_job("test")

    assert lms.requests
    assert HealthCheckRun.objects.get().requested_by == staff
    assert _network_run(client)["state"] == "finished"


def test_the_last_findings_stay_until_the_new_ones_are_there(
    client: APIClient, staff: User
) -> None:
    """A test that waits for the worker must not make earlier warnings disappear."""
    results = [
        {"check": "sign_in", "title": "Sign-in", "level": "warn", "message": "Down.", "doc_url": ""}
    ]
    earlier = timezone.now() - timedelta(hours=1)
    HealthCheckRun.objects.create(created_at=earlier, finished_at=earlier, results=results)

    services.request_network_checks(staff)

    shown = _network_run(client)
    assert (shown["state"], shown["finished_at"], shown["results"]) == ("waiting", None, results)


# --- Manual items ---


def test_staff_mark_a_manual_item_as_done_and_take_it_back(client: APIClient, staff: User) -> None:
    """The page shows who marked it, when, and the note."""

    def backups() -> dict[str, Any]:
        items = client.get(SETUP).json()["checklist"]
        [item] = [item for item in items if item["key"] == "backups"]
        return dict(item)

    assert (backups()["state"], backups()["acknowledged_by"]) == ("todo", None)

    body = {"key": "backups", "note": "Nightly"}
    assert client.post(ACKNOWLEDGE, body, format="json").status_code == 204
    done = backups()
    assert (done["state"], done["acknowledged_by"], done["note"]) == ("done", "Staff", "Nightly")
    assert done["acknowledged_at"]

    assert client.delete(f"{ACKNOWLEDGE}backups/").status_code == 204
    assert client.delete(f"{ACKNOWLEDGE}backups/").status_code == 204
    assert backups()["state"] == "todo"


def test_only_manual_items_can_be_marked(client: APIClient) -> None:
    """Nobody can tick off something that Engage finds out itself."""
    for body in ({"key": "sign_in"}, {"key": "nothing"}, {}, {"key": "backups", "note": "x" * 301}):
        assert client.post(ACKNOWLEDGE, body, format="json").status_code == 400
    assert client.delete(f"{ACKNOWLEDGE}sign_in/").status_code == 404
    assert not SetupAcknowledgement.objects.exists()


# --- Test email ---


def test_a_test_email_goes_only_to_the_person_who_asks(client: APIClient, staff: User) -> None:
    """An address in the request is ignored, and a double click sends one email."""
    for _ in range(2):
        response = client.post(TEST_EMAIL, {"to": "victim@example.com"}, format="json")
        assert response.status_code == 204

    email = OutboundEmail.objects.get()
    assert (email.to, email.user) == ("staff@example.edu", staff)


def test_a_fourth_test_email_in_an_hour_is_refused(client: APIClient, staff: User) -> None:
    """The limit counts stored emails, so it does not depend on the cache."""
    now = timezone.now()
    for minutes in (50, 40, 30):
        email = OutboundEmail.objects.create(
            to=staff.email, subject="Test", text="Test", user=staff, kind="setup_test"
        )
        OutboundEmail.objects.filter(pk=email.pk).update(
            created_at=now - timedelta(minutes=minutes)
        )

    response = client.post(TEST_EMAIL)

    assert response.status_code == 429
    assert 9 * 60 < int(response["Retry-After"]) <= 10 * 60
    assert OutboundEmail.objects.count() == 3

    # Older emails do not count, nor do those from before a correction of the clock.
    OutboundEmail.objects.update(created_at=now + timedelta(days=1))
    assert client.post(TEST_EMAIL).status_code == 204
    OutboundEmail.objects.update(created_at=now - timedelta(minutes=61), dedupe_key=None)
    assert client.post(TEST_EMAIL).status_code == 204


def test_a_test_email_needs_an_address(client: APIClient, staff: User) -> None:
    """The answer says why nothing is sent."""
    staff.email = None
    staff.save()

    response = client.post(TEST_EMAIL)

    assert response.status_code == 400
    assert "no email address" in response.content.decode()
