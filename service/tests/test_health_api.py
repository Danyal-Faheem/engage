"""The setup page API: who may use it, what it may never show, and its limits."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.db import DatabaseError, IntegrityError, models, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from engage.accounts.models import User
from engage.connectors.models import Connector, Course, SyncJob
from engage.events.models import Event
from engage.health import services
from engage.health.models import SetupAcknowledgement
from engage.health.results import CheckResult
from engage.health.services import Check, all_checks, local_check_rows
from engage.identity.models import LoginProvider, SAMLProviderConfig
from engage.integrations.models import ApiScope
from engage.integrations.services import issue_api_token
from engage.lti.models import (
    AgsScoreJob,
    EventLineItem,
    LTIContext,
    LTIDeployment,
    LTIRegistration,
    ToolKey,
)
from engage.notifications.models import OutboundEmail
from engage.organizations.models import Organization

pytestmark = pytest.mark.django_db

SETUP = "/api/v1/staff/setup/"
ACKNOWLEDGE = f"{SETUP}acknowledge/"
TEST_EMAIL = f"{SETUP}test-email/"
ENDPOINTS = [
    ("get", SETUP),
    ("post", ACKNOWLEDGE),
    ("delete", f"{ACKNOWLEDGE}backups/"),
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
    assert set(body) == {"generated_at", "checks", "checklist"}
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


def _text_fields(row: models.Model) -> Iterator[models.Field[Any, Any]]:
    """Yield the fields of a row that can hold free text."""
    for field in row._meta.concrete_fields:
        if isinstance(field, models.CharField | models.TextField) and not field.choices:
            yield field


@pytest.fixture
def install(settings: Any, monkeypatch: pytest.MonkeyPatch) -> list[models.Model]:
    """Fill every table that a check reads, and return the rows."""
    settings.DEBUG = False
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
    line_item = EventLineItem.objects.create(
        event=Event.objects.create(
            organization=Organization.objects.create(name="Chess", slug="chess"),
            title="Chess night",
            creator=officer,
            starts_at=now,
            ends_at=now + timedelta(hours=1),
        ),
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
        line_item,
        grade,
        key,
    ]


# Staff typed these to be read: the name of a provider or a connector, and the LMS's course key.
SHOWN_ON_PURPOSE = {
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
    client: APIClient, install: list[models.Model], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each text setting in turn holds an invented secret, and only the time zone is shown."""
    names = [
        name
        for name in dir(django_settings)
        if name.startswith(("ENGAGE_", "EMAIL_", "AWS_", "LTI_", "STATIC_", "MEDIA_", "SECRET_"))
        and isinstance(getattr(django_settings, name), str)
    ]
    assert {"SECRET_KEY", "EMAIL_HOST_PASSWORD", "ENGAGE_VAPID_PRIVATE_KEY"} <= set(names)
    shown = set()
    for name in names:
        for value in (SECRET, f"https://user:{SECRET}@engage.example.edu/{SECRET}"):
            with monkeypatch.context() as patch:
                patch.setattr(django_settings, name, value)
                if SECRET in json.dumps([local_check_rows(), services.doc_url("a.md")]):
                    shown.add(name)
    assert shown == {"ENGAGE_TIME_ZONE"}

    with monkeypatch.context() as patch:
        patch.setattr(django_settings, "ENGAGE_SECRETS_KEYS", (SECRET,))
        assert SECRET not in client.get(SETUP).content.decode()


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

    OutboundEmail.objects.update(created_at=now - timedelta(minutes=61))
    assert client.post(TEST_EMAIL).status_code == 204


def test_a_test_email_needs_an_address(client: APIClient, staff: User) -> None:
    """The answer says why nothing is sent."""
    staff.email = None
    staff.save()

    response = client.post(TEST_EMAIL)

    assert response.status_code == 400
    assert "no email address" in response.content.decode()
