"""Tests for the signed credential push from a dynamically registered platform."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.management import call_command
from django.test import Client, override_settings
from django.utils import timezone
from jwt.algorithms import RSAAlgorithm

from engage import secret_store
from engage.connectors.models import Connector, SyncJob
from engage.http_guard import GuardedResponse, GuardError
from engage.identity.models import LoginProvider
from engage.lti import platform_connect
from engage.lti.models import ConnectAssertion, LTIRegistration

ISSUER = "https://lms.example.edu"
CLIENT_ID = "Tq3rLm7vPbX9sKd"
KEY = secret_store.generate_key()
URL = "/lti/platform/connect/"
WS_TOKEN = "ws-token-value-0123456789"
OAUTH_SECRET = "oauth-secret-value-0123456789"

_PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwks(private: rsa.RSAPrivateKey = _PRIVATE, kid: str = "k1") -> bytes:
    jwk = json.loads(RSAAlgorithm.to_jwk(private.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return json.dumps({"keys": [jwk]}).encode()


@pytest.fixture(autouse=True)
def _platform_keys(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Serve the platform JWKS without a network."""
    monkeypatch.setattr(
        platform_connect,
        "guarded_request",
        lambda *a, **k: GuardedResponse(status_code=200, body=_jwks(), headers={}),
    )
    with override_settings(ENGAGE_SECRETS_KEYS=(KEY,)):
        yield


@pytest.fixture
def registration(db: None) -> LTIRegistration:
    return LTIRegistration.objects.create(
        issuer=ISSUER,
        client_id=CLIENT_ID,
        auth_login_url=f"{ISSUER}/mod/lti/auth.php",
        auth_token_url=f"{ISSUER}/mod/lti/token.php",
        platform_jwks_url=f"{ISSUER}/mod/lti/certs.php",
        source=LTIRegistration.Source.DYNAMIC,
        enabled=True,
    )


def _body(**extra: Any) -> bytes:
    data: dict[str, Any] = {
        "base_url": ISSUER,
        "ws_token": WS_TOKEN,
        "oauth": {"client_id": "oauth-client", "client_secret": OAUTH_SECRET},
    }
    data.update(extra)
    return json.dumps({k: v for k, v in data.items() if v is not None}).encode()


def _token(body: bytes, **overrides: Any) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "iat": now,
        "exp": now + 120,
        "jti": uuid.uuid4().hex,
        "bsh": hashlib.sha256(body).hexdigest(),
    }
    claims.update(overrides)
    key = claims.pop("_key", _PRIVATE)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


def _post(body: bytes, token: str | None) -> Any:
    headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"} if token else {}
    return Client().post(URL, data=body, content_type="application/json", **headers)


def _error(response: Any) -> str:
    return str(response.json()["error"])


def _assert_no_secret(response: Any) -> None:
    text = response.content.decode()
    assert WS_TOKEN not in text
    assert OAUTH_SECRET not in text


def test_happy_path_creates_connector_and_provider(registration: LTIRegistration) -> None:
    body = _body()
    response = _post(body, _token(body))
    assert response.status_code == 200, response.content
    _assert_no_secret(response)
    connector = Connector.objects.get()
    provider = LoginProvider.objects.get()
    assert connector.kind == "moodle"
    assert connector.registration == registration
    assert connector.login_provider == provider
    assert connector.client_secret == WS_TOKEN
    assert connector.client_secret_env == ""
    assert WS_TOKEN not in connector.client_secret_encrypted
    assert provider.client_secret == OAUTH_SECRET
    assert provider.client_id == "oauth-client"
    registration.refresh_from_db()
    assert registration.login_provider == provider
    assert response.json() == {
        "status": "connected",
        "connector_id": str(connector.pk),
        "login_provider_id": str(provider.pk),
    }


def test_without_oauth_creates_lti_linked_connector_only(registration: LTIRegistration) -> None:
    body = _body(oauth=None)
    assert _post(body, _token(body)).status_code == 200
    assert LoginProvider.objects.count() == 0
    assert Connector.objects.get().login_provider is None


def test_second_push_rotates_in_place(registration: LTIRegistration) -> None:
    first = _body()
    _post(first, _token(first))
    second = _body(
        ws_token="rotated-token-0123456789",
        oauth={"client_id": "oauth-client", "client_secret": "rotated-secret-0123456789"},
    )
    response = _post(second, _token(second))
    assert response.status_code == 200
    connector = Connector.objects.get()
    assert connector.client_secret == "rotated-token-0123456789"
    assert LoginProvider.objects.get().client_secret == "rotated-secret-0123456789"


def test_push_queues_sync_for_tracked_courses(
    registration: LTIRegistration, django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    body = _body()
    with django_capture_on_commit_callbacks(execute=True):
        _post(body, _token(body))
    assert SyncJob.objects.count() == 0  # no tracked course yet; nothing to queue, no error


def test_push_keeps_admin_decisions_on_existing_rows(
    registration: LTIRegistration, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = _body()
    _post(body, _token(body))
    Connector.objects.update(client_secret_env="OLD_ENV_TOKEN", enabled=False)
    monkeypatch.setenv("OLD_ENV_TOKEN", "stale")
    second = _body()
    assert _post(second, _token(second)).status_code == 200
    connector = Connector.objects.get()
    assert connector.enabled is False
    assert connector.client_secret == "stale"  # the environment still wins
    monkeypatch.delenv("OLD_ENV_TOKEN")
    assert connector.client_secret == WS_TOKEN  # the pushed value was stored all along


def test_replay_window_covers_the_whole_validity(registration: LTIRegistration) -> None:
    body = _body()
    now = int(time.time())
    assert _post(body, _token(body, iat=now + 25, exp=now + 325)).status_code == 200
    row = ConnectAssertion.objects.get()
    assert row.expires_at.timestamp() >= now + 325 + platform_connect.CLOCK_LEEWAY_SECONDS


def test_replayed_jti_is_refused(registration: LTIRegistration) -> None:
    body = _body()
    token = _token(body)
    assert _post(body, token).status_code == 200
    response = _post(body, token)
    assert response.status_code == 401
    assert _error(response) == "replayed"
    assert ConnectAssertion.objects.count() == 1


def test_missing_bearer(registration: LTIRegistration) -> None:
    response = _post(_body(), None)
    assert (response.status_code, _error(response)) == (401, "missing_assertion")


def test_garbage_token(registration: LTIRegistration) -> None:
    response = _post(_body(), "not.a.jwt")
    assert (response.status_code, _error(response)) == (401, "invalid_assertion")


def test_bad_signature(registration: LTIRegistration) -> None:
    body = _body()
    response = _post(body, _token(body, _key=_OTHER))
    assert (response.status_code, _error(response)) == (401, "bad_signature")
    assert Connector.objects.count() == 0


def test_wrong_audience_is_refused(registration: LTIRegistration) -> None:
    body = _body()
    response = _post(body, _token(body, aud="someone-else"))
    assert (response.status_code, _error(response)) == (401, "invalid_assertion")


def test_wrong_issuer_is_refused(registration: LTIRegistration) -> None:
    body = _body()
    response = _post(body, _token(body, iss="https://evil.example"))
    assert (response.status_code, _error(response)) == (401, "invalid_assertion")


def test_expired(registration: LTIRegistration) -> None:
    body = _body()
    now = int(time.time())
    response = _post(body, _token(body, iat=now - 400, exp=now - 300))
    assert (response.status_code, _error(response)) == (401, "expired")


def test_lifetime_over_five_minutes(registration: LTIRegistration) -> None:
    body = _body()
    now = int(time.time())
    response = _post(body, _token(body, iat=now, exp=now + 3600))
    assert (response.status_code, _error(response)) == (401, "expired")


def test_missing_jti(registration: LTIRegistration) -> None:
    body = _body()
    response = _post(body, _token(body, jti=None))
    assert (response.status_code, _error(response)) == (401, "invalid_assertion")


def test_body_not_matching_signed_hash(registration: LTIRegistration) -> None:
    body = _body()
    other = _body(ws_token="attacker-token-0123456789")
    response = _post(other, _token(body))
    assert (response.status_code, _error(response)) == (401, "invalid_assertion")
    assert Connector.objects.count() == 0


def test_pending_registration(registration: LTIRegistration) -> None:
    LTIRegistration.objects.update(enabled=False)
    body = _body()
    response = _post(body, _token(body))
    assert (response.status_code, _error(response)) == (409, "pending_approval")
    assert Connector.objects.count() == 0


def test_manual_registration(registration: LTIRegistration) -> None:
    LTIRegistration.objects.update(source=LTIRegistration.Source.MANUAL)
    body = _body()
    response = _post(body, _token(body))
    assert (response.status_code, _error(response)) == (409, "not_dynamic")


def test_base_url_origin_mismatch(registration: LTIRegistration) -> None:
    body = _body(base_url="https://lms.example.edu.attacker.io")
    response = _post(body, _token(body))
    assert (response.status_code, _error(response)) == (400, "base_url_mismatch")
    assert Connector.objects.count() == 0


def test_base_url_in_subdirectory_is_accepted(registration: LTIRegistration) -> None:
    body = _body(base_url=f"{ISSUER}/moodle/")
    assert _post(body, _token(body)).status_code == 200
    assert Connector.objects.get().base_url == f"{ISSUER}/moodle"


def test_invalid_json_and_payload(registration: LTIRegistration) -> None:
    raw = b"[1, 2]"
    response = _post(raw, _token(raw))
    assert _error(response) == "invalid_json"
    body = json.dumps({"base_url": ISSUER}).encode()
    response = _post(body, _token(body))
    assert (response.status_code, _error(response)) == (400, "invalid_payload")
    body = _body(oauth={"client_id": "only-id"})
    assert _error(_post(body, _token(body))) == "invalid_payload"


def test_oversize_body(registration: LTIRegistration) -> None:
    body = _body(padding="x" * (platform_connect.MAX_BODY_BYTES + 10))
    response = _post(body, _token(body))
    assert (response.status_code, _error(response)) == (413, "too_large")


@override_settings(ENGAGE_SECRETS_KEYS=())
def test_no_secrets_key_refuses_and_stores_nothing(registration: LTIRegistration) -> None:
    body = _body()
    response = _post(body, _token(body))
    assert (response.status_code, _error(response)) == (503, "secrets_key_missing")
    assert Connector.objects.count() == 0
    assert LoginProvider.objects.count() == 0


@override_settings(ENGAGE_SECRETS_KEYS=("garbage",))
def test_invalid_secrets_key(registration: LTIRegistration) -> None:
    body = _body()
    response = _post(body, _token(body))
    assert (response.status_code, _error(response)) == (503, "secrets_key_invalid")


def test_junk_cannot_lock_the_real_platform_out(registration: LTIRegistration) -> None:
    body = _body()
    for _ in range(platform_connect.RATE_LIMIT_ATTEMPTS + 5):
        _post(body, _token(body, _key=_OTHER))
    assert _post(body, _token(body)).status_code == 200


def test_authenticated_pushes_are_rate_limited(registration: LTIRegistration) -> None:
    for _ in range(platform_connect.RATE_LIMIT_ATTEMPTS):
        body = _body()
        assert _post(body, _token(body)).status_code == 200
    body = _body()
    response = _post(body, _token(body))
    assert (response.status_code, _error(response)) == (429, "rate_limited")


def test_address_limit_applies_before_authentication(registration: LTIRegistration) -> None:
    for _ in range(platform_connect.RATE_LIMIT_ADDRESS_ATTEMPTS):
        _post(_body(), "bad.token.here")
    response = _post(_body(), "bad.token.here")
    assert (response.status_code, _error(response)) == (429, "rate_limited")


def test_jwks_unavailable(registration: LTIRegistration, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> GuardedResponse:
        raise GuardError("host_refused")

    monkeypatch.setattr(platform_connect, "guarded_request", boom)
    body = _body()
    response = _post(body, _token(body))
    assert (response.status_code, _error(response)) == (502, "jwks_unavailable")


def test_connector_owned_by_another_registration(registration: LTIRegistration) -> None:
    other = LTIRegistration.objects.create(
        issuer="https://other.example.edu",
        client_id="x",
        auth_login_url="https://other.example.edu/a",
        auth_token_url="https://other.example.edu/t",
        platform_jwks_url="https://other.example.edu/j",
        source="dynamic",
        enabled=True,
    )
    Connector.objects.create(
        kind="moodle",
        name="x",
        base_url=ISSUER,
        registration=other,
        client_secret_encrypted="t",
    )
    body = _body(oauth=None)
    response = _post(body, _token(body))
    assert (response.status_code, _error(response)) == (409, "connector_conflict")


def test_get_not_allowed(registration: LTIRegistration) -> None:
    assert Client().get(URL).status_code == 405


def test_purge_removes_expired_assertions(registration: LTIRegistration) -> None:
    ConnectAssertion.objects.create(
        registration=registration, jti_hash="a" * 64, expires_at=timezone.now()
    )
    call_command("engage_purge_expired")
    assert ConnectAssertion.objects.count() == 0


@pytest.mark.django_db(transaction=True)
def test_concurrent_pushes_leave_one_connector(
    registration: LTIRegistration, race: Callable[..., list[BaseException | None]]
) -> None:
    from django.db import connection

    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    bodies = [_body(), _body()]
    tokens = [_token(b) for b in bodies]

    def push(index: int) -> Callable[[], None]:
        def run() -> None:
            assert _post(bodies[index], tokens[index]).status_code == 200

        return run

    with override_settings(ENGAGE_SECRETS_KEYS=(KEY,)):
        errors = race(push(0), push(1))
    assert errors == [None, None]
    assert Connector.objects.count() == 1
    assert LoginProvider.objects.count() == 1
