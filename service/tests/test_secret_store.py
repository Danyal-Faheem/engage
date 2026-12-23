"""Tests for encrypted secret storage on connectors and login providers."""

from __future__ import annotations

import ast
from collections.abc import Callable
from datetime import timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import jwt
import pytest
from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db.models import Model
from django.test import override_settings
from django.utils import timezone
from jwt.algorithms import RSAAlgorithm

from engage import secret_store
from engage.accounts.models import User
from engage.connectors.models import Connector
from engage.events.models import CalendarFeedToken, Event
from engage.identity.models import (
    LoginProvider,
    SAMLProviderConfig,
    validate_secret_env_name,
)
from engage.integrations.models import WebhookEndpoint
from engage.lti.models import ToolKey
from engage.lti.tool_keys import (
    active_and_recent_public_jwks,
    get_active_tool_key,
    rotate_tool_key,
    signing_key,
)
from engage.organizations.models import Organization

KEY_A = secret_store.generate_key()
KEY_B = secret_store.generate_key()

# Every variable that settings.py reads is either refused as the name of an LMS secret or listed
# here. If a new one fails the test below, decide: add a secret to BLOCKED_SECRET_ENV_VARS in
# secret_store.py, and anything else to this list.
NOT_SECRET_SETTINGS = frozenset(
    """
    APP_PUBLIC_HOSTS CSRF_TRUSTED_ORIGINS DEFAULT_FROM_EMAIL EMAIL_HOST EMAIL_PORT EMAIL_TIMEOUT
    EMAIL_USE_SSL EMAIL_USE_TLS ENGAGE_ALLOW_INSECURE_DEV ENGAGE_AUDIT_RETENTION_DAYS
    ENGAGE_BASE_DIR ENGAGE_CACHE_DIR ENGAGE_CLUB_APPLICATIONS ENGAGE_CLUB_APPLICATION_MIN_FOUNDERS
    ENGAGE_CLUB_RENEWAL_GRACE_DAYS ENGAGE_DEMO_MODE ENGAGE_DR_ALLOW_PRIVATE_HOSTS
    ENGAGE_EMAIL_BACKEND ENGAGE_EVENT_ANSWER_RETENTION_DAYS ENGAGE_EVENT_APPROVAL
    ENGAGE_IMPORT_COUNTS_FOR_BADGES ENGAGE_IMPORT_MAX_ROWS ENGAGE_IMPORT_RETENTION_DAYS
    ENGAGE_IMPORT_UNCLAIMED_DAYS
    ENGAGE_INSECURE_LOCAL ENGAGE_LINK_PREVIEWS ENGAGE_LOG_FORMAT ENGAGE_LOG_LEVEL
    ENGAGE_LTI_VALIDATOR ENGAGE_MEDIA_BACKEND ENGAGE_MEDIA_ROOT ENGAGE_MOODLE_LEARNER_ROLES
    ENGAGE_MOODLE_STAFF_ROLES ENGAGE_OFFICER_APPOINTMENTS ENGAGE_PUBLIC_BASE_URL
    ENGAGE_PUBLIC_CALENDAR ENGAGE_RECOMMENDATION_MIN_PEERS ENGAGE_SPACE_ARCHIVE_AFTER_DAYS
    ENGAGE_SPA_DIR ENGAGE_SYNC_MAX_ENROLLMENTS ENGAGE_SYNC_RETENTION_DAYS ENGAGE_TEST_FAKE_CANVAS
    ENGAGE_TEST_FAKE_LMS ENGAGE_TEST_FAKE_OAUTH ENGAGE_TEST_FAKE_SSO ENGAGE_THROTTLE_ANON
    ENGAGE_THROTTLE_ATTENDANCE_CORRECTION ENGAGE_THROTTLE_AUTH_CALLBACK ENGAGE_THROTTLE_AUTH_LOGIN
    ENGAGE_THROTTLE_CALENDAR_FEED ENGAGE_THROTTLE_CALENDAR_FEED_ADDRESS
    ENGAGE_THROTTLE_CALENDAR_TOKEN ENGAGE_THROTTLE_COHOST ENGAGE_THROTTLE_EXPORT
    ENGAGE_THROTTLE_FEEDBACK ENGAGE_THROTTLE_PUSH_SUBSCRIBE ENGAGE_THROTTLE_SAML_ACS
    ENGAGE_THROTTLE_USER ENGAGE_TIME_ZONE ENGAGE_TRUSTED_PROXY_COUNT ENGAGE_TRUST_PROXY
    ENGAGE_VAPID_PUBLIC_KEY ENGAGE_VAPID_SUBJECT LTI_FRAME_ANCESTORS STATIC_STORAGE_BACKEND
    """.split()
)


def _provider(**extra: Any) -> LoginProvider:
    values: dict[str, Any] = {
        "kind": "moodle",
        "name": "Moodle",
        "base_url": "https://lms.example.edu",
        "client_id": "cid",
        "client_secret_env": "",
    }
    values.update(extra)
    return LoginProvider.objects.create(**values)


@override_settings(ENGAGE_SECRETS_KEYS=(KEY_A,))
def test_round_trip_and_ciphertext_is_not_plain() -> None:
    token = secret_store.encrypt("s3cret-value")
    assert "s3cret-value" not in token
    assert secret_store.decrypt(token) == "s3cret-value"


@override_settings(ENGAGE_SECRETS_KEYS=())
def test_missing_key_refuses_and_reports() -> None:
    with pytest.raises(secret_store.SecretStoreError) as info:
        secret_store.encrypt("x")
    assert info.value.code == secret_store.CODE_KEY_MISSING
    problem = secret_store.key_problem()
    assert problem is not None
    assert problem.code == secret_store.CODE_KEY_MISSING


@override_settings(ENGAGE_SECRETS_KEYS=("not-a-fernet-key",))
def test_invalid_key_is_reported_without_echoing_it() -> None:
    problem = secret_store.key_problem()
    assert problem is not None
    assert problem.code == secret_store.CODE_KEY_INVALID
    assert "not-a-fernet-key" not in problem.detail


def test_rotation_new_key_first_old_key_still_decrypts() -> None:
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_A,)):
        old = secret_store.encrypt("value")
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_B, KEY_A)):
        assert secret_store.decrypt(old) == "value"
        new = secret_store.reencrypt(old)
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_B,)):
        assert secret_store.decrypt(new) == "value"
        with pytest.raises(secret_store.SecretStoreError):
            secret_store.decrypt(old)


@pytest.mark.django_db
@override_settings(ENGAGE_SECRETS_KEYS=(KEY_A,))
def test_env_wins_over_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(
        client_secret_env="MY_SECRET_ENV",
        client_secret_encrypted=secret_store.encrypt("from-db"),
    )
    monkeypatch.setenv("MY_SECRET_ENV", "from-env")
    assert provider.client_secret == "from-env"
    assert provider.secret_source == "environment"
    monkeypatch.delenv("MY_SECRET_ENV")
    assert provider.client_secret == "from-db"
    assert provider.secret_source == "database"


def _names_read_by_settings() -> set[str]:
    """Collect the literal names that settings.py passes to its environment helpers."""
    source = Path(str(apps.get_app_config("identity").path)).parent / "project" / "settings.py"
    readers = {"_env", "_env_bool", "_env_list", "_validated_positive_int", "_validated_rate"}
    names = set()
    for node in ast.walk(ast.parse(source.read_text())):
        if (
            isinstance(node, ast.Call)
            and (ast.unparse(node.func) in readers | {"os.environ.get", "os.getenv"})
            and isinstance(node.args[0], ast.Constant)
        ):
            names.add(str(node.args[0].value))
        elif isinstance(node, ast.Subscript) and ast.unparse(node.value) == "os.environ":
            assert isinstance(node.slice, ast.Constant)
            names.add(str(node.slice.value))
    return names


def test_every_setting_is_refused_as_a_secret_name_or_known_to_be_harmless() -> None:
    """A new secret setting must not become a value staff can send to a host of their choice."""
    names = _names_read_by_settings()
    assert {"DATABASE_URL", "ENGAGE_SECRETS_KEY", "ENGAGE_THROTTLE_USER"} <= names
    undecided = {
        name
        for name in names
        if not secret_store.is_blocked_secret_env(name) and name not in NOT_SECRET_SETTINGS
    }
    assert undecided == set()
    assert not {n for n in NOT_SECRET_SETTINGS if secret_store.is_blocked_secret_env(n)}


@pytest.mark.parametrize(
    "name",
    [
        "HTTP_PROXY",  # a proxy URL can hold a password
        "HTTPS_PROXY",
        "ALL_PROXY",
        "https_proxy",
        "AWS_SECRET_ACCESS_KEY",
        "DATABASE_ADMIN_URL",
        "DJANGO_SECRET_KEY",
        "EMAIL_HOST_PASSWORD",
        "EMAIL_HOST_USER",
        "ENGAGE_CACHE_URL",
        "ENGAGE_DB_ADMIN_PASSWORD",
        "ENGAGE_DB_PASSWORD",
        "ENGAGE_EMAIL_HOST_PASSWORD",
        "ENGAGE_METRICS_TOKEN",
        "ENGAGE_SECRETS_KEY",
        "ENGAGE_SECRET_KEY",
        "ENGAGE_SENTRY_DSN",
        "ENGAGE_VAPID_PRIVATE_KEY",
        "PGPASSWORD",
        "POSTGRES_ADMIN_PASSWORD",
        "SENTRY_DSN",
        " engage_secrets_key ",
    ],
)
def test_secrets_of_engage_itself_are_refused_as_an_lms_secret(name: str) -> None:
    assert secret_store.is_blocked_secret_env(name)
    with pytest.raises(ValidationError, match="own variable|uppercase"):
        validate_secret_env_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "ENGAGE_OAUTH_OPENEDX_SECRET",
        "ENGAGE_OAUTH_CLIENT_SECRET",
        "ENGAGE_CONNECTOR_OPENEDX_SECRET",
        "ENGAGE_CONNECTOR_CLIENT_SECRET",
        "ENGAGE_CONNECTOR_MOODLE_TOKEN",
        "ENGAGE_CONNECTOR_CANVAS_TOKEN",
        "ENGAGE_MOODLE_OAUTH_SECRET",
        "ENGAGE_DEMO_CONNECTOR_SECRET",
        "FAKE_CANVAS_API_TOKEN",
    ],
)
def test_names_that_installs_use_for_lms_secrets_still_work(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(name, "lms-secret")
    assert validate_secret_env_name(name) == name
    assert secret_store.resolve_client_secret(name, "") == "lms-secret"


@pytest.mark.django_db
@override_settings(ENGAGE_SECRETS_KEYS=(KEY_A,))
def test_a_row_that_already_names_an_engage_secret_never_gets_its_value(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Rows saved before the name was refused fall back to the stored secret, or to none."""
    monkeypatch.setenv("ENGAGE_SECRETS_KEY", KEY_A)
    provider = _provider(client_secret_env="ENGAGE_SECRETS_KEY")
    assert provider.client_secret == ""
    assert provider.secret_source == "blocked"
    assert "ENGAGE_SECRETS_KEY" in caplog.text
    assert KEY_A not in caplog.text
    provider.client_secret_encrypted = secret_store.encrypt("from-db")
    assert provider.client_secret == "from-db"
    assert provider.secret_source == "blocked"


@pytest.mark.django_db
@override_settings(ENGAGE_SECRETS_KEYS=())
def test_undecryptable_stored_secret_resolves_empty_without_logging_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_A,)):
        token = secret_store.encrypt("topsecret")
    provider = _provider(client_secret_encrypted=token)
    assert provider.client_secret == ""
    assert "topsecret" not in caplog.text
    assert token not in caplog.text


@pytest.mark.django_db
def test_clean_requires_env_or_stored_secret() -> None:
    provider = LoginProvider(
        kind="moodle", name="m", base_url="https://x.example", client_id="c", client_secret_env=""
    )
    with pytest.raises(ValidationError):
        provider.clean()
    provider.client_secret_encrypted = "token"
    provider.clean()


@pytest.mark.django_db
def test_encrypted_column_is_not_a_form_field_and_not_in_repr() -> None:
    from django.forms import modelform_factory

    form = modelform_factory(Connector, fields="__all__")
    assert "client_secret_encrypted" not in form.base_fields
    connector = Connector(name="c", client_secret_encrypted="ciphertext-here")
    assert "ciphertext-here" not in repr(connector)
    assert "ciphertext-here" not in str(connector)


@pytest.mark.django_db
def test_reencrypt_command_moves_rows_to_new_key() -> None:
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_A,)):
        provider = _provider(client_secret_encrypted=secret_store.encrypt("v"))
    out = StringIO()
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_B, KEY_A)):
        call_command("engage_reencrypt_secrets", "--dry-run", stdout=out)
        provider.refresh_from_db()
        before = provider.client_secret_encrypted
        call_command("engage_reencrypt_secrets", stdout=out)
    provider.refresh_from_db()
    assert provider.client_secret_encrypted != before
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_B,)):
        assert provider.client_secret == "v"


@pytest.mark.django_db
def test_reencrypt_command_keeps_lti_signing_working_without_the_old_key() -> None:
    """After a secrets key rotation, a signature still verifies against the published JWKS."""
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_A,)):
        rotate_tool_key()
        tool_key = rotate_tool_key()
    assert tool_key is not None
    before = tool_key.private_key_encrypted
    out = StringIO()
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_B, KEY_A)):
        call_command("engage_reencrypt_secrets", "--dry-run", stdout=out)
        tool_key.refresh_from_db()
        assert tool_key.private_key_encrypted == before
        call_command("engage_reencrypt_secrets", stdout=out)
    # The retired key has nothing left to re-encrypt.
    assert "re-encrypted 1 stored secret(s)" in out.getvalue()
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_B,)):
        token = jwt.encode({"sub": "s"}, signing_key(get_active_tool_key()), algorithm="RS256")
    published = next(jwk for jwk in active_and_recent_public_jwks() if jwk["kid"] == tool_key.kid)
    assert jwt.decode(token, RSAAlgorithm.from_jwk(published), algorithms=["RS256"]) == {"sub": "s"}


def _event() -> Event:
    officer = User.objects.create_user(email="officer@example.edu")
    club = Organization.objects.create(slug="club", name="Club", created_by=officer)
    start = timezone.now()
    return Event.objects.create(
        organization=club,
        creator=officer,
        title="Event",
        starts_at=start,
        ends_at=start + timedelta(hours=1),
    )


# One row to hold a value in every encrypted column of the model.
ENCRYPTED_ROWS: dict[type[Model], Callable[[], Model]] = {
    CalendarFeedToken: lambda: CalendarFeedToken.objects.create(
        user=User.objects.create_user(email="feed@example.edu"), token_hash="hash"
    ),
    Connector: lambda: Connector.objects.create(name="Connector"),
    Event: _event,
    LoginProvider: _provider,
    SAMLProviderConfig: lambda: SAMLProviderConfig.objects.create(
        provider=_provider(kind="saml", client_id="saml")
    ),
    ToolKey: lambda: ToolKey.objects.create(kid="kid", public_jwk={}, is_active=True),
    WebhookEndpoint: lambda: WebhookEndpoint.objects.create(
        name="Webhook", url="https://hooks.example.edu/"
    ),
}


@pytest.mark.django_db
def test_reencrypt_command_covers_every_encrypted_field() -> None:
    """A model field the command forgets would be unreadable once the old key is dropped."""
    fields = [
        (model, field.name)
        for model in apps.get_models()
        for field in model._meta.local_fields
        if field.name.endswith("_encrypted")
        or (model is Event and field.name in {"checkin_pin", "checkin_secret"})
    ]
    unknown = {model for model, _name in fields} - ENCRYPTED_ROWS.keys()
    assert not unknown, "Cover these in engage_reencrypt_secrets, then add a row above."
    rows = {model: create() for model, create in ENCRYPTED_ROWS.items()}
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_A,)):
        for model, name in fields:
            token = secret_store.encrypt(f"{model.__name__}.{name}")
            model._default_manager.filter(pk=rows[model].pk).update(**{name: token})

    out = StringIO()
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_B, KEY_A)):
        call_command("engage_reencrypt_secrets", stdout=out)
    assert f"re-encrypted {len(fields)} stored secret(s)" in out.getvalue()

    missed = []
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_B,)):
        for model, name in fields:
            token = model._default_manager.values_list(name, flat=True).get(pk=rows[model].pk)
            try:
                assert secret_store.decrypt(token) == f"{model.__name__}.{name}"
            except secret_store.SecretStoreError:
                missed.append(f"{model.__name__}.{name}")
    assert missed == []


@pytest.mark.django_db
def test_reencrypt_command_names_a_webhook_it_cannot_open() -> None:
    """A webhook left behind by an earlier key rotation is named, and nothing is changed."""
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_A,)):
        good = _provider(client_secret_encrypted=secret_store.encrypt("v"))
    before = good.client_secret_encrypted
    WebhookEndpoint.objects.create(
        name="Old hook", url="https://hooks.example.edu/", secret_encrypted="garbage"
    )
    with (
        override_settings(ENGAGE_SECRETS_KEYS=(KEY_B, KEY_A)),
        pytest.raises(CommandError, match='"Old hook".*Nothing was changed'),
    ):
        call_command("engage_reencrypt_secrets")
    good.refresh_from_db()
    assert good.client_secret_encrypted == before


@pytest.mark.django_db
def test_reencrypt_command_changes_nothing_when_a_row_is_undecryptable() -> None:
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_A,)):
        good = _provider(client_secret_encrypted=secret_store.encrypt("v"))
    bad = _provider(client_id="other", client_secret_encrypted="garbage")
    before = good.client_secret_encrypted
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_B, KEY_A)), pytest.raises(CommandError):
        call_command("engage_reencrypt_secrets")
    good.refresh_from_db()
    bad.refresh_from_db()
    assert good.client_secret_encrypted == before
    assert bad.client_secret_encrypted == "garbage"


@pytest.mark.django_db
@override_settings(ENGAGE_SECRETS_KEYS=())
def test_reencrypt_command_without_key_errors() -> None:
    with pytest.raises(CommandError):
        call_command("engage_reencrypt_secrets")


@pytest.mark.django_db
@override_settings(ENGAGE_SECRETS_KEYS=(KEY_A,))
def test_doctor_reports_stored_secret_and_key_without_leaking() -> None:
    _provider(client_secret_encrypted=secret_store.encrypt("leak-me-not"))
    out = StringIO()
    try:
        call_command("engage_doctor", "--skip-network", stdout=out)
    except CommandError:
        pass
    text = out.getvalue()
    assert "leak-me-not" not in text
    assert "ENGAGE_SECRETS_KEY is valid" in text
    assert "secret found in the database (encrypted)" in text


@pytest.mark.django_db
def test_doctor_fails_when_stored_secret_needs_a_missing_key() -> None:
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY_A,)):
        _provider(client_secret_encrypted=secret_store.encrypt("v"))
    out = StringIO()
    with override_settings(ENGAGE_SECRETS_KEYS=()), pytest.raises(CommandError):
        call_command("engage_doctor", "--skip-network", stdout=out)
    assert "ENGAGE_SECRETS_KEY is not set" in out.getvalue() or "FAIL" in out.getvalue()


@pytest.mark.django_db
@override_settings(ENGAGE_SECRETS_KEYS=())
def test_doctor_fails_without_a_key_even_when_nothing_is_stored() -> None:
    # Each new event stores its check-in PIN under the key, so a missing key is a failure.
    out = StringIO()
    with pytest.raises(CommandError):
        call_command("engage_doctor", "--skip-network", stdout=out)
    text = out.getvalue()
    assert "FAIL" in text
    assert "ENGAGE_SECRETS_KEY is not set" in text
    assert "Generate one with" in text
