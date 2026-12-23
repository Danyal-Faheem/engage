"""A file of people makes accounts that only the right sign-in can open, and changes no other."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import QuerySet
from django.utils import timezone

from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.identity.adapters.base import Profile
from engage.identity.models import (
    EMAIL_ADDRESS_NAMEID_FORMAT,
    PERSISTENT_NAMEID_FORMAT,
    LoginProvider,
    ProviderAccount,
    SAMLProviderConfig,
)
from engage.identity.services import create_imported_account, resolve_provider_user
from engage.imports.models import ImportBatch, ImportedPerson, ImportRow
from engage.integrations.models import WebhookEndpoint, WebhookEventType
from engage.jobs.services import run_pending_jobs
from engage.lti.models import LTIIdentity, LTIRegistration
from imports_support import NOTHING, apply, check, outcome, run, sent, start_apply

ISSUER = "https://moodle.example.edu"
SARA = {"source_id": "p-1", "subject": "sub-1", "display_name": "KHAN S"}
UNSPECIFIED = "urn:oasis:names:tc:SAML:1.1:nameid-format:unspecified"


@pytest.fixture
def staff(db: None) -> User:
    """The staff member who runs the import."""
    return User.objects.create_user(email="imp-staff@example.edu", is_staff=True)


@pytest.fixture
def provider(db: None) -> LoginProvider:
    """The sign-in that the people in a file use."""
    return LoginProvider.objects.create(
        kind="openedx",
        name="Open edX",
        base_url="https://lms.example.edu",
        client_id="c",
        client_secret_env="TEST_SECRET",
    )


@pytest.fixture
def registration(db: None) -> LTIRegistration:
    """An LTI platform that sends people by its own identifiers."""
    return LTIRegistration.objects.create(
        issuer=ISSUER,
        client_id="lti",
        auth_login_url=f"{ISSUER}/auth",
        auth_token_url=f"{ISSUER}/token",
        platform_jwks_url=f"{ISSUER}/certs",
    )


def _saml(**config: Any) -> LoginProvider:
    """A SAML provider with some of its settings."""
    provider = LoginProvider.objects.create(kind="saml", name="Campus SAML")
    SAMLProviderConfig.objects.create(
        provider=provider,
        idp_entity_id="https://idp.example.edu",
        idp_sso_url="https://idp.example.edu/sso",
        idp_x509_cert_pem="certificate",
        **config,
    )
    return provider


def _account(user: User, provider: LoginProvider, subject: str = "sub-1") -> ProviderAccount:
    return ProviderAccount.objects.create(user=user, provider=provider, external_user_id=subject)


def _row(user: User) -> dict[str, Any]:
    """Return every stored field of an account."""
    (values,) = User.objects.filter(pk=user.pk).values()
    return values


# Webhooks are queued after a commit, so this needs real transactions.
@pytest.mark.django_db(transaction=True)
def test_a_person_gets_an_account_without_an_address_a_password_or_rights(
    staff: User, provider: LoginProvider
) -> None:
    WebhookEndpoint.objects.create(
        name="Campus", url="https://hooks.example.edu/engage", events=list(WebhookEventType.values)
    )
    batch = run(
        staff,
        "people",
        {**SARA, "email_hint": "sara@example.edu"},
        login_provider=provider,
    )

    assert batch.counts["create"] == 1
    user = ProviderAccount.objects.get(provider=provider, external_user_id="sub-1").user
    assert user.display_name == "KHAN S"
    assert user.email is None
    assert not user.has_usable_password()
    assert (user.is_active, user.is_staff, user.is_superuser) == (True, False, False)
    assert user.last_login is None
    assert user.unclaimed_since is not None
    person = ImportedPerson.objects.get()
    assert (person.source_key, person.source_id, person.subject) == ("old", "p-1", "sub-1")
    assert person.first_batch == person.last_batch == batch
    event = AuditEvent.objects.get(action="account.imported")
    assert (event.actor, event.object_id) == (staff, str(user.pk))
    assert event.changes == {"batch_id": str(batch.pk)}
    assert sent() == NOTHING


def test_the_address_in_a_file_is_kept_on_the_review_row_only(
    staff: User, provider: LoginProvider
) -> None:
    run(staff, "people", {**SARA, "email_hint": "sara@example.edu"}, login_provider=provider)

    assert ImportRow.objects.get().values["email_hint"] == "sara@example.edu"
    everything_else = [
        list(User.objects.values()),
        list(ImportedPerson.objects.values()),
        list(ProviderAccount.objects.values()),
        list(ImportBatch.objects.values()),
        list(AuditEvent.objects.values()),
    ]
    assert "sara@" not in json.dumps(everything_else, default=str)


def test_a_person_can_be_named_by_their_id_on_an_lti_platform(
    staff: User, registration: LTIRegistration
) -> None:
    subject = "s" * 512
    run(staff, "people", {**SARA, "subject": subject}, lti_registration=registration)

    assert LTIIdentity.objects.get(registration=registration).subject == subject
    assert not ProviderAccount.objects.exists()


def test_an_id_longer_than_a_login_provider_can_send_is_refused(
    staff: User, provider: LoginProvider
) -> None:
    batch = run(staff, "people", {**SARA, "subject": "s" * 256}, login_provider=provider)

    assert outcome(batch) == ("error", [("subject", "max_length")])


def test_the_first_sign_in_opens_the_imported_account(staff: User, provider: LoginProvider) -> None:
    run(staff, "people", SARA, login_provider=provider)
    imported = ProviderAccount.objects.get().user

    user = resolve_provider_user(
        provider,
        Profile(
            external_user_id="sub-1", username="sara", email="sara@example.edu", name="Sara Khan"
        ),
    )

    assert user.pk == imported.pk
    assert (user.display_name, user.email, user.unclaimed_since) == (
        "Sara Khan",
        "sara@example.edu",
        None,
    )


@pytest.mark.parametrize("rights", [{}, {"is_staff": True}])
def test_an_account_in_use_is_not_changed(
    staff: User, provider: LoginProvider, rights: dict[str, bool]
) -> None:
    user = User.objects.create_user(email="sara@example.edu", display_name="Sara Khan", **rights)
    _account(user, provider)
    before = _row(user)

    batch = run(
        staff, "people", {**SARA, "email_hint": "other@example.edu"}, login_provider=provider
    )

    assert outcome(batch) == ("unchanged", [("", "in_use")])
    # The ID in the file belongs to the account from now on, so the import did write something.
    assert batch.counts["written"] == 1
    assert _row(user) == before
    assert User.objects.count() == 2
    assert not AuditEvent.objects.filter(action="account.imported").exists()
    # The person is known now, so files of memberships and attendance can name them.
    assert ImportedPerson.objects.get().source_id == "p-1"
    assert outcome(run(staff, "people", SARA, login_provider=provider)) == ("unchanged", [])


def test_a_closed_account_is_skipped(staff: User, provider: LoginProvider) -> None:
    user = User.objects.create_user(display_name="Sara Khan", is_active=False)
    _account(user, provider)

    batch = run(staff, "people", SARA, login_provider=provider)

    assert outcome(batch) == ("skip", [("", "closed")])
    assert User.objects.count() == 2
    assert not ImportedPerson.objects.exists()


def test_the_same_file_again_only_restarts_the_time_an_account_waits(
    staff: User, provider: LoginProvider
) -> None:
    tom = {"source_id": "p-2", "subject": "sub-2", "display_name": "Tom"}
    run(staff, "people", SARA, tom, login_provider=provider)
    long_ago = timezone.now() - timedelta(days=300)
    User.objects.filter(unclaimed_since__isnull=False).update(unclaimed_since=long_ago)
    profile = Profile(external_user_id="sub-2", username="tom", email=None, name="Tom Lee")
    claimed = resolve_provider_user(provider, profile)
    before = _row(claimed)

    batch = run(staff, "people", {**SARA, "display_name": "Other"}, tom, login_provider=provider)

    assert {name: n for name, n in batch.counts.items() if n} == {"unchanged": 2}
    waiting = ProviderAccount.objects.get(external_user_id="sub-1").user
    assert waiting.unclaimed_since is not None
    assert waiting.unclaimed_since > long_ago
    assert waiting.display_name == "KHAN S"
    assert _row(claimed) == before
    assert set(ImportedPerson.objects.values_list("last_batch", flat=True)) == {batch.pk}


def test_a_known_person_cannot_get_another_sign_in_id(
    staff: User, provider: LoginProvider, registration: LTIRegistration
) -> None:
    run(staff, "people", SARA, login_provider=provider)

    other_id = run(staff, "people", {**SARA, "subject": "sub-9"}, login_provider=provider)
    other_platform = run(staff, "people", SARA, lti_registration=registration)

    assert outcome(other_id) == outcome(other_platform) == ("error", [("subject", "changed")])
    assert ImportedPerson.objects.get().subject == "sub-1"
    assert User.objects.count() == 2


def test_one_sign_in_id_belongs_to_one_person_of_a_source(
    staff: User, provider: LoginProvider
) -> None:
    twin = {**SARA, "source_id": "p-2"}
    batch = run(staff, "people", SARA, twin, login_provider=provider)
    later = run(staff, "people", twin, login_provider=provider)
    elsewhere = run(staff, "people", twin, login_provider=provider, source="other")

    assert outcome(batch, 2) == ("create", [])
    assert outcome(batch, 3) == outcome(later) == ("error", [("subject", "repeated")])
    assert outcome(elsewhere) == ("unchanged", [("", "in_use")])
    assert ProviderAccount.objects.count() == 1


def test_staff_are_told_when_an_address_already_has_an_account(
    staff: User, provider: LoginProvider
) -> None:
    User.objects.create_user(email="sara@example.edu", display_name="Sara Khan")

    batch = run(
        staff, "people", {**SARA, "email_hint": "Sara@Example.edu"}, login_provider=provider
    )

    assert outcome(batch) == ("create", [("email_hint", "possible_duplicate")])
    assert User.objects.count() == 3


@pytest.mark.parametrize("sign_in", ["login_provider", "lti_registration"])
def test_a_sign_in_that_is_turned_off_stops_a_people_file_at_every_step(
    staff: User, provider: LoginProvider, registration: LTIRegistration, sign_in: str
) -> None:
    """A registration that waits for approval is turned off as well."""
    source = provider if sign_in == "login_provider" else registration

    def turn(enabled: bool) -> None:
        source.enabled = enabled
        source.save()

    turn(False)
    with pytest.raises(ValidationError, match="turned off") as refused:
        check(staff, "people", SARA, **{sign_in: source})
    assert list(refused.value.message_dict) == [f"{sign_in}_id"]
    assert not ImportBatch.objects.exists()

    turn(True)
    batch = check(staff, "people", SARA, **{sign_in: source})
    turn(False)
    with pytest.raises(ValidationError, match="turned off"):
        start_apply(staff, batch)

    turn(True)
    start_apply(staff, batch)
    turn(False)
    run_pending_jobs()
    batch.refresh_from_db()
    assert (batch.status, "turned off" in batch.error_message) == ("failed", True)
    assert User.objects.get() == staff

    turn(True)
    assert apply(staff, batch).counts["create"] == 1


@pytest.mark.parametrize(
    "config",
    [
        {"nameid_format": EMAIL_ADDRESS_NAMEID_FORMAT},
        # The attribute decides, and these hold the address whatever the NameID is.
        {"subject_attribute": "mail"},
        {"subject_attribute": " Mail "},
        {"subject_attribute": "emailAddress"},
        {"subject_attribute": "urn:oid:0.9.2342.19200300.100.1.3"},
        {"subject_attribute": "campusAddress", "email_attribute": "campusAddress"},
    ],
)
def test_a_sign_in_that_identifies_people_by_address_is_refused(
    staff: User, config: dict[str, str]
) -> None:
    provider = _saml(**config)

    with pytest.raises(ValidationError) as refused:
        check(staff, "people", SARA, login_provider=provider)

    assert list(refused.value.message_dict) == ["login_provider_id"]
    assert not ImportBatch.objects.exists()


@pytest.mark.parametrize("nameid_format", ["", UNSPECIFIED])
def test_an_address_as_sign_in_id_is_refused_when_nothing_says_it_is_permanent(
    staff: User, nameid_format: str
) -> None:
    batch = run(
        staff,
        "people",
        {**SARA, "subject": "sara@example.edu"},
        {**SARA, "source_id": "p-2", "subject": "20240001"},
        login_provider=_saml(nameid_format=nameid_format),
    )

    assert outcome(batch, 2) == ("error", [("subject", "reusable")])
    assert outcome(batch, 3) == ("create", [])


@pytest.mark.parametrize(
    "config",
    [
        {"nameid_format": PERSISTENT_NAMEID_FORMAT},
        {"nameid_format": EMAIL_ADDRESS_NAMEID_FORMAT, "subject_attribute": "eduPersonUniqueId"},
        {"subject_attribute": "eduPersonPrincipalName", "email_attribute": "mail"},
    ],
)
def test_a_permanent_sign_in_id_can_look_like_an_address(
    staff: User, config: dict[str, str]
) -> None:
    batch = run(
        staff, "people", {**SARA, "subject": "28c5@example.edu"}, login_provider=_saml(**config)
    )

    assert outcome(batch) == ("create", [])


@pytest.mark.parametrize("bindings", [(), ("login_provider", "lti_registration")])
def test_a_file_of_people_needs_exactly_one_sign_in(
    staff: User,
    provider: LoginProvider,
    registration: LTIRegistration,
    bindings: tuple[str, ...],
) -> None:
    both = {"login_provider": provider, "lti_registration": registration}

    with pytest.raises(ValidationError):
        check(staff, "people", SARA, **{name: both[name] for name in bindings})


def test_a_repeated_person_and_changes_since_the_check_are_decided_again(
    staff: User, provider: LoginProvider
) -> None:
    """The check read an empty database. By the time of the import, somebody has signed in."""
    batch = check(
        staff,
        "people",
        SARA,
        SARA,
        {"source_id": "p-3", "subject": "sub-3", "display_name": "Tom"},
        login_provider=provider,
    )
    assert outcome(batch, 3) == ("error", [("source_id", "repeated")])
    signed_in = resolve_provider_user(
        provider, Profile(external_user_id="sub-1", username="sara", email=None, name="Sara Khan")
    )
    before = _row(signed_in)
    closed = User.objects.create_user(is_active=False)
    _account(closed, provider, "sub-3")

    apply(staff, batch)

    assert outcome(batch, 2) == ("unchanged", [("", "in_use")])
    assert outcome(batch, 4) == ("skip", [("", "closed")])
    assert _row(signed_in) == before


def test_an_account_made_between_the_look_and_the_insert_is_used(
    provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The unique identity decides. The account that lost is rolled back with it."""
    user = User.objects.create_user(display_name="Sara Khan")
    _account(user, provider)
    first = QuerySet.first
    looks: list[Any] = []

    def miss_once(self: QuerySet[Any]) -> Any:
        if not looks:
            looks.append(self)
            return None
        return first(self)

    monkeypatch.setattr(QuerySet, "first", miss_once)
    found, is_new = create_imported_account(
        display_name="KHAN S", subject="sub-1", provider=provider
    )

    assert (found.pk, is_new) == (user.pk, False)
    assert User.objects.get().display_name == "Sara Khan"


def test_a_failure_with_no_other_account_behind_it_is_raised(
    provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(self: Any, *args: Any, **kwargs: Any) -> None:
        raise IntegrityError("something else")

    monkeypatch.setattr(ProviderAccount, "save", fail)
    with pytest.raises(IntegrityError, match="something else"):
        create_imported_account(display_name="KHAN S", subject="sub-1", provider=provider)

    assert not User.objects.exists()


_race_guarantee = pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="needs two connections at the same time, so PostgreSQL only",
)


@_race_guarantee
@pytest.mark.django_db(transaction=True)
def test_an_account_that_was_joined_in_the_meantime_is_not_kept_locked(
    provider: LoginProvider,
    race: Callable[..., list[BaseException | None]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second lock, on the account it was joined to, could be in the wrong order."""
    old, present = (User.objects.create_user(display_name=name) for name in ("Old", "Present"))
    ProviderAccount.objects.create(provider=provider, external_user_id="sub-1", user=old)
    locked = QuerySet.select_for_update
    joined = threading.Event()

    def join_first(rows: QuerySet[Any], *args: Any, **kwargs: Any) -> QuerySet[Any]:
        if not joined.is_set():
            joined.set()
            assert race(lambda: ProviderAccount.objects.update(user=present)) == [None]
        return locked(rows, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", join_first)
    with transaction.atomic():
        found, is_new = create_imported_account(
            display_name="KHAN S", subject="sub-1", provider=provider
        )
        assert (found, is_new) == (present, False)
        free = race(
            transaction.atomic(lambda: User.objects.select_for_update(nowait=True).get(pk=old.pk))
        )
    assert free == [None]


@_race_guarantee
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("attempt", range(5))
def test_an_import_racing_a_first_sign_in_makes_one_account(
    provider: LoginProvider, race: Callable[..., list[BaseException | None]], attempt: int
) -> None:
    profile = Profile(
        external_user_id="sub-1", username="sara", email="sara@example.edu", name="Sara Khan"
    )

    errors = race(
        lambda: create_imported_account(display_name="KHAN S", subject="sub-1", provider=provider),
        lambda: resolve_provider_user(provider, profile),
    )

    assert errors == [None, None]
    user = User.objects.get()
    assert (user.display_name, user.email, user.unclaimed_since) == (
        "Sara Khan",
        "sara@example.edu",
        None,
    )
