"""Tests for encrypted secret storage on connectors and login providers."""

from __future__ import annotations

from io import StringIO
from typing import Any

import jwt
import pytest
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.test import override_settings
from jwt.algorithms import RSAAlgorithm

from engage import secret_store
from engage.connectors.models import Connector
from engage.identity.models import LoginProvider
from engage.lti.tool_keys import (
    active_and_recent_public_jwks,
    get_active_tool_key,
    rotate_tool_key,
    signing_key,
)

KEY_A = secret_store.generate_key()
KEY_B = secret_store.generate_key()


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
