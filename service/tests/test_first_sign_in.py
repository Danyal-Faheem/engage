"""Tests for the first sign-in of an account that an import made."""

from __future__ import annotations

import threading
import time
import uuid
from datetime import timedelta
from functools import partial
from typing import Any

import pytest
from django.db import connection, transaction
from django.db.models import Model, QuerySet
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from engage.accounts.models import User
from engage.accounts.privacy import TOMBSTONE_DISPLAY_NAME, erase_user
from engage.audit.models import AuditEvent
from engage.identity import services as identity_services
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider, ProviderAccount
from engage.identity.services import (
    InactiveUserError,
    UnclaimedAccountError,
    attach_lti_identity,
    resolve_lti_only_user,
    resolve_provider_user,
)
from engage.lti.models import (
    NAMELESS_LEARNER,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    PendingLaunch,
)
from engage.lti.services import _digest, create_framed_deep_link_session

SUBJECT = "student-1"


@pytest.fixture
def provider(db: None) -> LoginProvider:
    return LoginProvider.objects.create(
        kind="openedx",
        name="Campus sign-in",
        base_url="https://lms.example.edu",
        client_id="engage",
        client_secret_env="ENGAGE_TEST_SECRET",
    )


@pytest.fixture
def registration(db: None) -> LTIRegistration:
    return LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-client",
        auth_login_url="https://lms.example.edu/login/",
        auth_token_url="https://lms.example.edu/token/",
        platform_jwks_url="https://lms.example.edu/jwks.json",
    )


def _launch(registration: LTIRegistration, **fields: Any) -> tuple[PendingLaunch, str]:
    deployment, _ = LTIDeployment.objects.get_or_create(
        registration=registration, deployment_id="1"
    )
    token, correlation = uuid.uuid4().hex, uuid.uuid4().hex
    values: dict[str, Any] = {
        "token_hash": _digest(token),
        "correlation_hash": _digest(correlation),
        "registration": registration,
        "deployment": deployment,
        "subject": SUBJECT,
        "resource_link_id": "link",
        "display_name": "Sara Khan",
        "expires_at": timezone.now() + timedelta(minutes=5),
    }
    launch = PendingLaunch.objects.create(**{**values, **fields})
    return launch, f"/lti/continue/{token}/?c={correlation}"


def _profile(**fields: Any) -> Profile:
    values: dict[str, Any] = {
        "external_user_id": SUBJECT,
        "username": "sara",
        "email": "sara@example.edu",
        "name": "Sara Khan",
    }
    return Profile(**{**values, **fields})


def test_accounts_that_no_import_made_sign_in_with_the_same_queries(
    provider: LoginProvider, registration: LTIRegistration, client: Client
) -> None:
    """The first sign-in of an imported account must cost everybody else nothing."""
    launch, _path = _launch(registration)
    other_launch, _path = _launch(registration, subject="student-2")
    _launch_row, first_path = _launch(registration, subject="student-3")
    _launch_row, second_path = _launch(registration, subject="student-3")
    owner = User.objects.create_user(email="owner@example.edu", display_name="Owner")
    steps = {
        "provider, new account": lambda: resolve_provider_user(provider, _profile()),
        "provider, known account": lambda: resolve_provider_user(provider, _profile()),
        "launch, new account": lambda: resolve_lti_only_user(launch),
        "launch, known account": lambda: resolve_lti_only_user(launch),
        "attach, new identity": lambda: attach_lti_identity(other_launch, owner),
        "attach, known identity": lambda: attach_lti_identity(other_launch, owner),
        "launch link, new account": lambda: client.get(first_path),
        "launch link, known account": lambda: Client().get(second_path),
    }
    counts = {}
    for name, step in steps.items():
        with CaptureQueriesContext(connection) as queries:
            step()
        counts[name] = len(queries)
    assert counts == {
        "provider, new account": 9,
        "provider, known account": 6,
        "launch, new account": 7,
        "launch, known account": 3,
        "attach, new identity": 11,
        "attach, known identity": 6,
        "launch link, new account": 28,
        "launch link, known account": 28,
    }


def _imported(**identity: Any) -> User:
    """Make an account the way an import does: a name from the file and one identity."""
    user = User.objects.create_user(display_name="KHAN S", unclaimed_since=timezone.now())
    if "provider" in identity:
        ProviderAccount.objects.create(user=user, external_user_id=SUBJECT, **identity)
    else:
        LTIIdentity.objects.create(user=user, subject=SUBJECT, **identity)
    return user


def test_first_sign_in_through_a_provider_completes_the_imported_account(
    provider: LoginProvider,
) -> None:
    imported = _imported(provider=provider)

    user = resolve_provider_user(provider, _profile())

    assert user.pk == imported.pk
    assert user.display_name == "Sara Khan"
    assert user.email == "sara@example.edu"
    assert user.unclaimed_since is None
    assert User.objects.get(pk=user.pk).unclaimed_since is None
    event = AuditEvent.objects.get(action="identity.claimed")
    assert event.object_id == str(user.pk)
    assert event.changes == {"user_id": str(user.pk)}

    # The next sign-in is an ordinary one: it changes neither the name nor the address.
    again = resolve_provider_user(provider, _profile(name="Someone", email="new@example.edu"))
    assert (again.pk, again.display_name, again.email) == (user.pk, "Sara Khan", user.email)
    assert AuditEvent.objects.filter(action="identity.claimed").count() == 1


def test_first_sign_in_leaves_an_address_that_another_account_has(provider: LoginProvider) -> None:
    owner = User.objects.create_user(email="Sara@example.edu", display_name="Owner")
    imported = _imported(provider=provider)

    user = resolve_provider_user(provider, _profile())

    assert (user.pk, user.email, user.unclaimed_since) == (imported.pk, None, None)
    owner.refresh_from_db()
    assert owner.email == "Sara@example.edu"


def test_first_sign_in_survives_losing_the_race_for_an_address(
    provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    User.objects.create_user(email="sara@example.edu", display_name="Owner")
    imported = _imported(provider=provider)
    # The other account takes the address after the check.
    monkeypatch.setattr(identity_services, "_address_if_free", lambda email, owner=None: email)

    user = resolve_provider_user(provider, _profile())

    assert (user.pk, user.email, user.unclaimed_since) == (imported.pk, None, None)
    assert user.display_name == "Sara Khan"


def test_first_sign_in_keeps_the_name_from_the_file_when_the_provider_gives_none(
    provider: LoginProvider,
) -> None:
    _imported(provider=provider)
    user = resolve_provider_user(provider, _profile(name="", email=None))
    assert (user.display_name, user.email, user.unclaimed_since) == ("KHAN S", None, None)


def test_a_closed_imported_account_is_refused(
    provider: LoginProvider, registration: LTIRegistration, client: Client
) -> None:
    imported = _imported(provider=provider)
    User.objects.filter(pk=imported.pk).update(is_active=False)
    with pytest.raises(InactiveUserError):
        resolve_provider_user(provider, _profile())

    launched = _imported(registration=registration)
    User.objects.filter(pk=launched.pk).update(is_active=False)
    _launch_row, path = _launch(registration)
    assert client.get(path).status_code == 403
    assert User.objects.filter(unclaimed_since__isnull=False).count() == 2


def test_first_launch_completes_the_imported_account(
    registration: LTIRegistration, client: Client
) -> None:
    imported = _imported(registration=registration)
    launch, path = _launch(registration, email="sara@example.edu")

    response = client.get(path)

    assert response.status_code == 302
    assert client.session["_auth_user_id"] == str(imported.pk)
    imported.refresh_from_db()
    assert imported.display_name == "Sara Khan"
    assert imported.unclaimed_since is None
    # A launch never gives an account an address.
    assert imported.email is None
    launch.refresh_from_db()
    assert launch.is_consumed
    assert AuditEvent.objects.filter(action="identity.claimed").count() == 1
    assert User.objects.count() == 1


def test_a_first_launch_without_a_name_keeps_the_name_from_the_file(
    registration: LTIRegistration, client: Client
) -> None:
    imported = _imported(registration=registration)
    _launch_row, path = _launch(registration, display_name=NAMELESS_LEARNER)

    assert client.get(path).status_code == 302

    imported.refresh_from_db()
    assert (imported.display_name, imported.unclaimed_since) == ("KHAN S", None)


def test_a_launch_that_fails_its_checks_completes_nothing(
    registration: LTIRegistration, client: Client
) -> None:
    imported = _imported(registration=registration)
    _launch_row, path = _launch(registration)
    _expired, expired_path = _launch(registration, expires_at=timezone.now())

    assert client.get(path.split("?")[0]).status_code == 400
    assert client.get(expired_path).status_code == 400

    imported.refresh_from_db()
    assert imported.unclaimed_since is not None
    assert "_auth_user_id" not in client.session


@pytest.mark.parametrize("model", [ProviderAccount, LTIIdentity])
def test_an_account_imported_while_someone_signs_in_is_completed_too(
    provider: LoginProvider,
    registration: LTIRegistration,
    monkeypatch: pytest.MonkeyPatch,
    model: type[Model],
) -> None:
    """The import commits after the first lookup, so the new account fails on the identity."""
    imported = _imported(
        **({"provider": provider} if model is ProviderAccount else {"registration": registration})
    )
    launch, _path = _launch(registration)
    first = QuerySet.first
    missed: list[bool] = []

    def miss_once(self: QuerySet[Any]) -> Any:
        if self.model is model and not missed:
            missed.append(True)
            return None
        return first(self)

    monkeypatch.setattr(QuerySet, "first", miss_once)
    if model is ProviderAccount:
        user = resolve_provider_user(provider, _profile())
        assert (user.pk, user.unclaimed_since) == (imported.pk, None)
    else:
        with pytest.raises(UnclaimedAccountError):
            resolve_lti_only_user(launch)
    assert missed
    assert User.objects.count() == 1


def test_erasure_clears_the_marker(provider: LoginProvider) -> None:
    imported = _imported(provider=provider)
    erase_user(imported)
    imported.refresh_from_db()
    assert imported.unclaimed_since is None

    # The person can still come back by signing in, with a new account.
    user = resolve_provider_user(provider, _profile())
    assert user.pk != imported.pk


def test_adoption_clears_the_marker(provider: LoginProvider, registration: LTIRegistration) -> None:
    imported = _imported(registration=registration)
    launch, _path = _launch(registration)
    owner = resolve_provider_user(provider, _profile())

    assert attach_lti_identity(launch, owner).pk == owner.pk

    imported.refresh_from_db()
    assert (imported.is_active, imported.unclaimed_since) == (False, None)
    assert LTIIdentity.objects.get().user_id == owner.pk


def test_the_framed_picker_is_no_sign_in(registration: LTIRegistration) -> None:
    imported = _imported(registration=registration)
    launch, _path = _launch(registration)

    session, _token = create_framed_deep_link_session(launch)

    assert session.user is None
    imported.refresh_from_db()
    assert imported.unclaimed_since is not None


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks")
def test_two_first_sign_ins_at_once_complete_the_account_once(
    provider: LoginProvider, race: Any
) -> None:
    imported = _imported(provider=provider)
    users: list[User] = []

    def sign_in() -> None:
        users.append(resolve_provider_user(provider, _profile()))

    assert race(*[sign_in] * 4) == [None] * 4
    assert {user.pk for user in users} == {imported.pk}
    assert all(user.unclaimed_since is None and user.email for user in users)
    assert AuditEvent.objects.filter(action="identity.claimed").count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks")
@pytest.mark.parametrize("delay", [0, 0.004, 0.008, 0.016])
@pytest.mark.parametrize("by_launch", [False, True])
def test_first_sign_in_racing_an_erasure_never_reaches_the_erased_account(
    provider: LoginProvider,
    registration: LTIRegistration,
    race: Any,
    by_launch: bool,
    delay: float,
) -> None:
    """Either order is fine: a signed-in account that is erased, or a new account."""
    imported = _imported(
        **({"registration": registration} if by_launch else {"provider": provider})
    )
    _launch_row, path = _launch(registration)
    statuses: list[int] = []

    def sign_in() -> None:
        if by_launch:
            statuses.append(Client().get(path).status_code)
        else:
            resolve_provider_user(provider, _profile())

    def erase() -> None:
        time.sleep(delay)
        erase_user(imported)

    assert race(sign_in, erase) == [None, None]
    # The erasure can delete the pending launch first, and the link is then invalid.
    assert set(statuses) <= {302, 400}
    imported.refresh_from_db()
    assert imported.deleted_at is not None
    assert (imported.email, imported.unclaimed_since) == (None, None)
    assert imported.display_name == TOMBSTONE_DISPLAY_NAME
    assert not LTIIdentity.objects.filter(user=imported).exists()
    assert not ProviderAccount.objects.filter(user=imported).exists()
    assert not User.objects.filter(unclaimed_since__isnull=False).exists()


def _someone_waits_for_a_lock() -> bool:
    with connection.cursor() as cursor:
        # Within a transaction the view would show the same answer each time.
        cursor.execute("SELECT pg_stat_clear_snapshot()")
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        return bool(cursor.fetchone()[0])


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks")
def test_a_launch_waits_for_its_account_with_nothing_else_locked(
    registration: LTIRegistration, race: Any
) -> None:
    """An erasure and a join hold the account when they need the launch and the identity."""
    user = _imported(registration=registration)
    User.objects.update(unclaimed_since=None)
    launch, path = _launch(registration)
    held = threading.Event()

    def erase_or_join() -> None:
        with transaction.atomic():
            User.objects.select_for_update(no_key=True).get(pk=user.pk)
            held.set()
            deadline = time.monotonic() + 10
            while not _someone_waits_for_a_lock():
                assert time.monotonic() < deadline
                time.sleep(0.01)
            PendingLaunch.objects.select_for_update(nowait=True).get(pk=launch.pk)
            LTIIdentity.objects.select_for_update(nowait=True).get(user=user)

    def open_the_link() -> None:
        assert held.wait(10)
        assert Client().get(path).status_code == 302

    assert race(erase_or_join, open_the_link) == [None, None]


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks")
@pytest.mark.parametrize("delay", [0, 0.004, 0.008, 0.016])
def test_first_launch_racing_an_adoption_ends_in_one_account(
    provider: LoginProvider, registration: LTIRegistration, race: Any, delay: float
) -> None:
    imported = _imported(registration=registration)
    owner = resolve_provider_user(provider, _profile())
    launch, _path = _launch(registration)
    _launch_row, path = _launch(registration)

    def adopt() -> None:
        time.sleep(delay)
        attach_lti_identity(launch, owner)

    assert race(partial(Client().get, path), adopt) == [None, None]
    imported.refresh_from_db()
    assert (imported.is_active, imported.unclaimed_since) == (False, None)
    assert LTIIdentity.objects.get().user_id == owner.pk
