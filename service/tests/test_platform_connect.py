"""Tests for the signed credential push from a dynamically registered platform."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
import warnings
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import CacheKeyWarning
from django.core.cache.backends.filebased import FileBasedCache
from django.core.management import call_command
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from jwt.algorithms import RSAAlgorithm

from engage import secret_store
from engage.accounts.models import User
from engage.audit.models import AuditEvent
from engage.connectors.models import Connector, Course, Enrollment, ExternalUser, SyncJob
from engage.http_guard import GuardedResponse, GuardError
from engage.identity.adapters.base import Profile
from engage.identity.models import LoginProvider
from engage.identity.services import resolve_provider_user
from engage.lti import platform_connect, views
from engage.lti.models import ConnectAssertion, LTIIdentity, LTIRegistration
from engage.lti.services import approve_registration

ISSUER = "https://lms.example.edu"
CLIENT_ID = "Tq3rLm7vPbX9sKd"
KEY = secret_store.generate_key()
URL = "/lti/platform/connect/"
DISCONNECT_URL = "/lti/platform/disconnect/"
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


def _post(body: bytes, token: str | None, url: str = URL) -> Any:
    headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"} if token else {}
    return Client().post(url, data=body, content_type="application/json", **headers)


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


def test_push_keeps_a_container_name_as_internal_url(registration: LTIRegistration) -> None:
    first = _body()
    assert _post(first, _token(first)).status_code == 200
    LoginProvider.objects.update(internal_base_url="http://moodle:8080")
    second = _body(ws_token="rotated-token-0123456789")
    response = _post(second, _token(second))
    assert response.status_code == 200, response.content
    assert LoginProvider.objects.get().internal_base_url == "http://moodle:8080"
    assert Connector.objects.get().client_secret == "rotated-token-0123456789"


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


def test_root_issuer_rejects_subdirectory_base_url(registration: LTIRegistration) -> None:
    """A root issuer rejects a subdirectory base_url with 400 base_url_mismatch."""
    body = _body(base_url=f"{ISSUER}/moodle/")
    response = _post(body, _token(body))
    assert (response.status_code, _error(response)) == (400, "base_url_mismatch")
    assert Connector.objects.count() == 0


def test_subdirectory_issuer_accepts_matching_base_url_and_rejects_others(db: None) -> None:
    """A subdirectory issuer accepts its normalized path and rejects sibling paths or root."""
    sub_issuer = f"{ISSUER}/moodle"
    sub_reg = LTIRegistration.objects.create(
        issuer=sub_issuer,
        client_id="sub-client",
        auth_login_url=f"{sub_issuer}/mod/lti/auth.php",
        auth_token_url=f"{sub_issuer}/mod/lti/token.php",
        platform_jwks_url=f"{sub_issuer}/mod/lti/certs.php",
        source=LTIRegistration.Source.DYNAMIC,
        enabled=True,
    )
    ok_body = _body(base_url=f"{sub_issuer}/")
    ok_resp = _post(ok_body, _token(ok_body, iss=sub_issuer, aud=sub_reg.client_id))
    assert ok_resp.status_code == 200
    assert Connector.objects.get().base_url == sub_issuer

    for bad_base in (f"{ISSUER}/other/", ISSUER):
        bad_body = _body(base_url=bad_base)
        bad_resp = _post(bad_body, _token(bad_body, iss=sub_issuer, aud=sub_reg.client_id))
        assert (bad_resp.status_code, _error(bad_resp)) == (400, "base_url_mismatch")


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


def test_authenticated_pushes_are_rate_limited(
    registration: LTIRegistration, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = int(time.time())
    monkeypatch.setattr(platform_connect.time, "time", lambda: 1_700_000_000.0)
    for _ in range(platform_connect.RATE_LIMIT_ATTEMPTS):
        body = _body()
        assert _post(body, _token(body, iat=now, exp=now + 120)).status_code == 200
    body = _body()
    response = _post(body, _token(body, iat=now, exp=now + 120))
    assert (response.status_code, _error(response)) == (429, "rate_limited")


def test_address_limit_applies_before_authentication(
    registration: LTIRegistration, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(platform_connect.time, "time", lambda: 1_700_000_000.0)
    for _ in range(platform_connect.RATE_LIMIT_ADDRESS_ATTEMPTS):
        _post(_body(), "bad.token.here")
    response = _post(_body(), "bad.token.here")
    assert (response.status_code, _error(response)) == (429, "rate_limited")


def test_rate_limit_file_based_cache_does_not_extend_blocked_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Blocked calls must not rewrite FileBasedCache or delay recovery in the next window."""
    fb_cache = FileBasedCache(str(tmp_path), params={"OPTIONS": {"MAX_ENTRIES": 100}})
    monkeypatch.setattr(platform_connect, "cache", fb_cache)
    now = [1_700_000_000.0]
    monkeypatch.setattr(platform_connect.time, "time", lambda: now[0])

    for _ in range(platform_connect.RATE_LIMIT_ATTEMPTS):
        platform_connect._rate_limit("reg:test-fb", platform_connect.RATE_LIMIT_ATTEMPTS)

    window = int(now[0] // platform_connect.RATE_LIMIT_WINDOW_SECONDS)
    for _ in range(5):
        with pytest.raises(platform_connect.ConnectError) as exc_info:
            platform_connect._rate_limit("reg:test-fb", platform_connect.RATE_LIMIT_ATTEMPTS)
        assert exc_info.value.code == "rate_limited"
    assert (
        fb_cache.get(f"lti-connect-attempts:reg:test-fb:{window}")
        == platform_connect.RATE_LIMIT_ATTEMPTS
    )

    now[0] += platform_connect.RATE_LIMIT_WINDOW_SECONDS
    platform_connect._rate_limit("reg:test-fb", platform_connect.RATE_LIMIT_ATTEMPTS)


def test_forwarded_for_with_whitespace_and_control_chars_avoids_cache_key_warning(
    registration: LTIRegistration, settings: Any
) -> None:
    """Hashed IP cache keys avoid CacheKeyWarning when X-Forwarded-For has dirty characters."""
    settings.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    client = Client()
    with warnings.catch_warnings():
        warnings.simplefilter("error", CacheKeyWarning)
        response = client.post(
            URL,
            data=_body(),
            content_type="application/json",
            HTTP_X_FORWARDED_FOR="198.51.100.1, 198.51.100.2\t \x07bad",
        )
    assert response.status_code == 401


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


def test_connector_conflict_matches_unnormalized_base_url(
    registration: LTIRegistration,
) -> None:
    """An existing Moodle connector with unnormalized base_url owned by another reg conflicts."""
    other = LTIRegistration.objects.create(
        issuer="https://other.example.edu",
        client_id="other-client",
        auth_login_url="https://other.example.edu/a",
        auth_token_url="https://other.example.edu/t",
        platform_jwks_url="https://other.example.edu/j",
        source="dynamic",
        enabled=True,
    )
    Connector.objects.create(
        kind="moodle",
        name="Existing Moodle",
        base_url="https://LMS.example.edu:443",
        registration=other,
        client_secret_encrypted="t",
    )
    body = _body(oauth=None)
    response = _post(body, _token(body))
    assert (response.status_code, _error(response)) == (409, "connector_conflict")
    assert Connector.objects.count() == 1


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


def test_paired_provider_refuses_push_from_different_site(db: None) -> None:
    """A registration paired with another site's provider cannot overwrite that provider."""
    provider = LoginProvider.objects.create(
        kind="moodle",
        name="Prod Moodle",
        base_url="https://prod.example.edu",
        client_id="prod-oauth-client",
        client_secret_encrypted=secret_store.encrypt("prod-oauth-secret"),
    )
    attacker_issuer = "https://attacker-moodle.example.edu"
    attacker_reg = LTIRegistration.objects.create(
        issuer=attacker_issuer,
        client_id="attacker-client",
        auth_login_url=f"{attacker_issuer}/mod/lti/auth.php",
        auth_token_url=f"{attacker_issuer}/mod/lti/token.php",
        platform_jwks_url=f"{attacker_issuer}/mod/lti/certs.php",
        login_provider=provider,
        source=LTIRegistration.Source.DYNAMIC,
        enabled=True,
    )
    body = _body(
        base_url=attacker_issuer,
        oauth={"client_id": "attacker-oauth", "client_secret": "attacker-secret"},
    )
    response = _post(body, _token(body, iss=attacker_issuer, aud=attacker_reg.client_id))
    assert (response.status_code, _error(response)) == (409, "connector_conflict")
    provider.refresh_from_db()
    assert provider.base_url == "https://prod.example.edu"
    assert provider.client_id == "prod-oauth-client"
    assert provider.client_secret == "prod-oauth-secret"


def test_unpaired_registration_refuses_provider_owned_by_enabled_registration(
    registration: LTIRegistration,
) -> None:
    """An unpaired registration cannot take over a provider linked to an enabled registration."""
    provider = LoginProvider.objects.create(
        kind="moodle",
        name="Existing Moodle",
        base_url=ISSUER,
        client_id="oauth-client",
        client_secret_encrypted=secret_store.encrypt("orig-secret"),
    )
    LTIRegistration.objects.create(
        issuer=ISSUER,
        client_id="other-enabled-client",
        auth_login_url=f"{ISSUER}/mod/lti/auth.php",
        auth_token_url=f"{ISSUER}/mod/lti/token.php",
        platform_jwks_url=f"{ISSUER}/mod/lti/certs.php",
        login_provider=provider,
        source=LTIRegistration.Source.DYNAMIC,
        enabled=True,
    )
    body = _body()
    response = _post(body, _token(body))
    assert (response.status_code, _error(response)) == (409, "connector_conflict")
    provider.refresh_from_db()
    assert provider.client_secret == "orig-secret"


def test_reregistration_supersede_rotates_secrets_and_moves_identities(
    registration: LTIRegistration,
) -> None:
    """Superseding an earlier registration moves connector/provider/identities and rotates."""
    staff = User.objects.create_user(email="staff@campus.edu", is_staff=True)
    learner = User.objects.create_user(email="learner@campus.edu")
    identity = LTIIdentity.objects.create(registration=registration, subject="sub-42", user=learner)

    first = _body()
    assert _post(first, _token(first)).status_code == 200

    r2 = LTIRegistration.objects.create(
        issuer=f"{ISSUER}/",
        client_id="new-client-id",
        auth_login_url=f"{ISSUER}/mod/lti/auth.php",
        auth_token_url=f"{ISSUER}/mod/lti/token.php",
        platform_jwks_url=f"{ISSUER}/mod/lti/certs.php",
        source=LTIRegistration.Source.DYNAMIC,
        enabled=False,
    )
    assert approve_registration(r2, approved_by=staff, supersede_same_issuer=True) is True

    registration.refresh_from_db()
    r2.refresh_from_db()
    identity.refresh_from_db()
    assert registration.enabled is False
    assert r2.enabled is True
    assert identity.registration == r2

    second = _body(
        ws_token="rotated-ws-token-0123456789",
        oauth={"client_id": "oauth-client", "client_secret": "rotated-oauth-0123456789"},
    )
    response = _post(second, _token(second, iss=r2.issuer, aud=r2.client_id))
    assert response.status_code == 200
    assert Connector.objects.count() == 1
    assert LoginProvider.objects.count() == 1
    connector = Connector.objects.get()
    provider = LoginProvider.objects.get()
    assert connector.registration == r2
    assert connector.client_secret == "rotated-ws-token-0123456789"
    assert provider.client_secret == "rotated-oauth-0123456789"


def test_trusted_internal_jwks_url_bypasses_guarded_request(
    registration: LTIRegistration, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    """Staff-configured trusted_internal_jwks_url bypasses guarded_request even in prod."""
    settings.DEBUG = False
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = False
    registration.trusted_internal_jwks_url = "http://moodle.internal/mod/lti/certs.php"
    registration.save(update_fields=["trusted_internal_jwks_url"])

    def fail_guard(*args: Any, **kwargs: Any) -> GuardedResponse:
        raise AssertionError("guarded_request must not be called")

    class FakeResponse:
        status_code = 200
        headers: dict[str, str] = {}

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def iter_content(self, chunk_size: int) -> Iterator[bytes]:
            yield _jwks()

    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_get(url: str, **kwargs: Any) -> FakeResponse:
        calls.append((url, kwargs))
        return FakeResponse()

    monkeypatch.setattr(platform_connect, "guarded_request", fail_guard)
    monkeypatch.setattr(platform_connect.requests, "get", fake_get)

    body = _body()
    response = _post(body, _token(body))
    assert response.status_code == 200
    assert len(calls) == 1
    assert calls[0][0] == "http://moodle.internal/mod/lti/certs.php"
    assert calls[0][1]["allow_redirects"] is False


def test_client_address_respects_trusted_proxy_setting(
    registration: LTIRegistration, settings: Any
) -> None:
    """X-Forwarded-For is ignored without SECURE_PROXY_SSL_HEADER and uses rightmost entry with."""
    client = Client()
    settings.SECURE_PROXY_SSL_HEADER = None
    for idx in range(platform_connect.RATE_LIMIT_ADDRESS_ATTEMPTS):
        res = client.post(
            URL,
            data=_body(),
            content_type="application/json",
            REMOTE_ADDR="192.0.2.10",
            HTTP_X_FORWARDED_FOR=f"198.51.100.{idx + 1}",
        )
        assert res.status_code == 401
    limited = client.post(
        URL,
        data=_body(),
        content_type="application/json",
        REMOTE_ADDR="192.0.2.10",
        HTTP_X_FORWARDED_FOR="198.51.100.250",
    )
    assert (limited.status_code, _error(limited)) == (429, "rate_limited")

    settings.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    for idx in range(platform_connect.RATE_LIMIT_ADDRESS_ATTEMPTS):
        res = client.post(
            URL,
            data=_body(),
            content_type="application/json",
            REMOTE_ADDR="10.0.0.1",
            HTTP_X_FORWARDED_FOR=f"203.0.113.{idx + 1}, 198.51.100.99",
        )
        assert res.status_code == 401
    spoof_blocked = client.post(
        URL,
        data=_body(),
        content_type="application/json",
        REMOTE_ADDR="10.0.0.1",
        HTTP_X_FORWARDED_FOR="203.0.113.200, 198.51.100.99",
    )
    assert (spoof_blocked.status_code, _error(spoof_blocked)) == (429, "rate_limited")
    other_proxy_client = client.post(
        URL,
        data=_body(),
        content_type="application/json",
        REMOTE_ADDR="10.0.0.1",
        HTTP_X_FORWARDED_FOR="203.0.113.200, 198.51.100.100",
    )
    assert other_proxy_client.status_code == 401


def test_jwks_cache_hits_and_refetches_once_on_rotated_kid(
    registration: LTIRegistration, monkeypatch: pytest.MonkeyPatch
) -> None:
    """JWKS is cached across pushes and refetched once when an unknown kid arrives."""
    current_jwks = [_jwks(_PRIVATE, kid="k1")]
    fetch_count = 0

    def counting_guard(*args: Any, **kwargs: Any) -> GuardedResponse:
        nonlocal fetch_count
        fetch_count += 1
        return GuardedResponse(status_code=200, body=current_jwks[0], headers={})

    monkeypatch.setattr(platform_connect, "guarded_request", counting_guard)

    b1 = _body()
    assert _post(b1, _token(b1)).status_code == 200
    assert fetch_count == 1

    b2 = _body()
    assert _post(b2, _token(b2)).status_code == 200
    assert fetch_count == 1

    # Rotate key on the platform: cache misses on k2 and triggers exactly one refetch.
    current_jwks[0] = _jwks(_OTHER, kid="k2")
    now = int(time.time())
    b3 = _body()
    rotated_tok = jwt.encode(
        {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "iat": now,
            "exp": now + 120,
            "jti": uuid.uuid4().hex,
            "bsh": hashlib.sha256(b3).hexdigest(),
        },
        _OTHER,
        algorithm="RS256",
        headers={"kid": "k2"},
    )
    assert _post(b3, rotated_tok).status_code == 200
    assert fetch_count == 2

    # An unknown kid that is still absent after refetch fails with bad_signature.
    b4 = _body()
    unknown_tok = jwt.encode(
        {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "iat": now,
            "exp": now + 120,
            "jti": uuid.uuid4().hex,
            "bsh": hashlib.sha256(b4).hexdigest(),
        },
        _OTHER,
        algorithm="RS256",
        headers={"kid": "missing-kid"},
    )
    miss_resp = _post(b4, unknown_tok)
    assert (miss_resp.status_code, _error(miss_resp)) == (401, "bad_signature")
    assert fetch_count == 3


def test_jwks_negative_caches_unknown_kid_to_prevent_refetch_amplification(
    registration: LTIRegistration, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repeated assertions with the same missing kid only fetch JWKS once within TTL."""
    from django.core.cache import cache

    cache.clear()
    fetch_count = 0

    def counting_guard(*args: Any, **kwargs: Any) -> GuardedResponse:
        nonlocal fetch_count
        fetch_count += 1
        return GuardedResponse(status_code=200, body=_jwks(_PRIVATE, kid="k1"), headers={})

    monkeypatch.setattr(platform_connect, "guarded_request", counting_guard)

    now = int(time.time())
    for _ in range(3):
        body = _body()
        bogus_tok = jwt.encode(
            {
                "iss": ISSUER,
                "aud": CLIENT_ID,
                "iat": now,
                "exp": now + 120,
                "jti": uuid.uuid4().hex,
                "bsh": hashlib.sha256(body).hexdigest(),
            },
            _OTHER,
            algorithm="RS256",
            headers={"kid": "bogus-kid"},
        )
        resp = _post(body, bogus_tok)
        assert (resp.status_code, _error(resp)) == (401, "bad_signature")

    assert fetch_count == 1


def test_jwks_negative_cache_preserves_jwks_unavailable_status(
    registration: LTIRegistration, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Transient JWKS fetch failures keep returning 502 jwks_unavailable within TTL."""
    from django.core.cache import cache

    cache.clear()
    fetch_count = 0

    def failing_guard(*args: Any, **kwargs: Any) -> GuardedResponse:
        nonlocal fetch_count
        fetch_count += 1
        raise GuardError("connection_failed")

    monkeypatch.setattr(platform_connect, "guarded_request", failing_guard)

    for _ in range(2):
        body = _body()
        resp = _post(body, _token(body))
        assert (resp.status_code, _error(resp)) == (502, "jwks_unavailable")

    assert fetch_count == 1


def test_sensitive_variables_decorators_present(registration: LTIRegistration) -> None:
    """Secret-bearing connect functions carry Django @sensitive_variables metadata."""
    body = _body()
    assert _post(body, _token(body)).status_code == 200

    assert getattr(platform_connect.handle_push, "sensitive_variables", None) == (
        "authorization",
        "body",
        "token",
        "credentials",
    )
    assert getattr(platform_connect._parse_credentials, "sensitive_variables", None) == (
        "body",
        "data",
        "ws_token",
        "oauth",
        "csecret",
        "client_secret",
    )
    fn: Any = views.platform_connect_view
    found_view_vars = None
    while fn is not None:
        if getattr(fn, "sensitive_variables", None) is not None:
            found_view_vars = fn.sensitive_variables
            break
        fn = getattr(fn, "__wrapped__", None)
    assert found_view_vars == ("body",)


@pytest.mark.django_db
@pytest.mark.parametrize("provider_kind", ["oidc", "saml"])
def test_moodle_connect_push_succeeds_when_registration_paired_with_institutional_sso(
    provider_kind: str,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """Moodle Connect preserves paired OIDC/SAML providers and creates an LTI-linked connector."""
    sso_provider = LoginProvider.objects.create(
        kind=provider_kind,
        name=f"Campus {provider_kind.upper()}",
        issuer="https://idp.example.edu" if provider_kind == "oidc" else "",
        client_id="sso-client" if provider_kind == "oidc" else "",
        enabled=True,
    )
    reg = LTIRegistration.objects.create(
        issuer=ISSUER,
        client_id=f"moodle-{provider_kind}-client",
        auth_login_url=f"{ISSUER}/mod/lti/auth.php",
        auth_token_url=f"{ISSUER}/mod/lti/token.php",
        platform_jwks_url=f"{ISSUER}/mod/lti/certs.php",
        login_provider=sso_provider,
        source=LTIRegistration.Source.DYNAMIC,
        enabled=True,
    )
    body = _body()
    with django_capture_on_commit_callbacks(execute=True):
        response = _post(body, _token(body, aud=reg.client_id))

    assert response.status_code == 200, response.content
    connector = Connector.objects.get(registration=reg)
    assert connector.kind == Connector.Kind.MOODLE
    assert connector.login_provider is None
    connector.full_clean()

    reg.refresh_from_db()
    assert reg.login_provider == sso_provider
    assert response.json() == {
        "status": "connected",
        "connector_id": str(connector.pk),
        "login_provider_id": None,
    }

    # Second push preserves registration.login_provider, and request_sync queues cleanly.
    from engage.connectors.models import Course
    from engage.connectors.services import request_sync

    Course.objects.create(
        connector=connector,
        external_id="42",
        title="Moodle 101",
        tracked=True,
    )
    second_body = _body(ws_token="rotated-ws-token-0123456789")
    second_resp = _post(second_body, _token(second_body, aud=reg.client_id))
    assert second_resp.status_code == 200
    assert second_resp.json()["login_provider_id"] is None
    reg.refresh_from_db()
    assert reg.login_provider == sso_provider

    job = request_sync(connector)
    assert job is not None
    assert SyncJob.objects.filter(connector=connector, status=SyncJob.Status.QUEUED).exists()


@pytest.mark.django_db
def test_moodle_connect_push_clears_stale_connector_login_provider_after_sso_switch(
    registration: LTIRegistration,
) -> None:
    """Switching a dynamic registration from Moodle SSO to OIDC clears connector.login_provider."""
    initial_body = _body()
    initial_res = _post(initial_body, _token(initial_body))
    assert initial_res.status_code == 200
    connector = Connector.objects.get(registration=registration)
    assert connector.login_provider is not None
    assert connector.login_provider.kind == "moodle"

    oidc_provider = LoginProvider.objects.create(
        kind="oidc",
        name="Campus OIDC",
        issuer="https://idp.example.edu",
        client_id="campus-oidc-client",
        enabled=True,
    )
    registration.login_provider = oidc_provider
    registration.save(update_fields=["login_provider", "updated_at"])

    rotated_body = _body(ws_token="rotated-after-oidc-switch-012345")
    repushed = _post(rotated_body, _token(rotated_body))
    assert repushed.status_code == 200
    assert repushed.json()["login_provider_id"] is None
    connector.refresh_from_db()
    assert connector.login_provider is None
    connector.full_clean()


def _pair_moodle_core(registration: LTIRegistration, base_url: str = ISSUER) -> LoginProvider:
    """Pair the registration with a Moodle 5.3+ core sign-in provider.

    Args:
        registration: The dynamic registration to pair.
        base_url: The site the core provider is configured for. Defaults to the registration's.

    Returns:
        The saved moodle_core provider.
    """
    provider = LoginProvider.objects.create(
        kind="moodle_core",
        name="Moodle core",
        base_url=base_url,
        client_id="core-oauth-client",
        client_secret_env="ENGAGE_TEST_CORE_SECRET",
        enabled=True,
    )
    registration.login_provider = provider
    registration.save(update_fields=["login_provider", "updated_at"])
    return provider


@pytest.mark.django_db
def test_moodle_core_pairing_ignores_a_pushed_oauth_block(registration: LTIRegistration) -> None:
    """A core-paired site is accepted with an oauth block, and the core provider keeps its client.

    Moodle 5.3+ core sign-in is set up on the site, so the pushed oauth client is not applied.
    """
    provider = _pair_moodle_core(registration)
    body = _body()
    response = _post(body, _token(body))

    assert response.status_code == 200, response.content
    provider.refresh_from_db()
    assert provider.kind == "moodle_core"
    assert provider.client_id == "core-oauth-client"
    assert response.json()["login_provider_id"] == str(provider.pk)
    _assert_no_secret(response)


@pytest.mark.django_db
def test_a_moodle_core_sign_in_links_the_roster_after_a_push(
    registration: LTIRegistration, django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    """After a push from a core-paired site, the learner's roster rows link on sign-in.

    The push sets the connector's login provider to the paired core provider, so the sign-in
    finds the roster rows and queues the launch sync for the tracked course.
    """
    provider = _pair_moodle_core(registration)
    body = _body(oauth=None)
    with django_capture_on_commit_callbacks(execute=True):
        assert _post(body, _token(body)).status_code == 200
    connector = Connector.objects.get(registration=registration)
    assert connector.login_provider == provider

    course = Course.objects.create(
        connector=connector, external_id="42", title="Moodle 101", tracked=True
    )
    roster_row = ExternalUser.objects.create(
        connector=connector, external_user_id="learner-7", username="learner7"
    )
    Enrollment.objects.create(course=course, external_user=roster_row, role=Enrollment.Role.LEARNER)
    learner = resolve_provider_user(
        provider,
        Profile(
            external_user_id="learner-7",
            username="learner7",
            email="learner7@example.edu",
            name="Learner Seven",
        ),
    )

    roster_row.refresh_from_db()
    assert roster_row.user == learner
    assert SyncJob.objects.filter(
        connector=connector, course=course, reason=SyncJob.Reason.LAUNCH
    ).exists()


@pytest.mark.django_db
def test_a_core_provider_for_another_site_is_not_linked_to_the_connector(
    registration: LTIRegistration,
) -> None:
    """A core provider configured for a different site stays paired but is not linked.

    The connector only takes the provider when it belongs to the registration's own site, so a
    sign-in cannot reach roster rows from another site.
    """
    _pair_moodle_core(registration, base_url="https://other.example.edu")
    body = _body(oauth=None)
    response = _post(body, _token(body))

    assert response.status_code == 200, response.content
    assert response.json()["login_provider_id"] is None
    assert Connector.objects.get(registration=registration).login_provider is None


def _disconnect_body(base_url: str = ISSUER, action: str | None = "disconnect") -> bytes:
    data: dict[str, Any] = {"base_url": base_url}
    if action is not None:
        data["action"] = action
    return json.dumps(data).encode()


def _disconnect(body: bytes | None = None, token: str | None = None) -> Any:
    payload = _disconnect_body() if body is None else body
    return _post(payload, token or _token(payload), DISCONNECT_URL)


def test_disconnect_turns_off_moodle_login_and_connector(registration: LTIRegistration) -> None:
    body = _body()
    assert _post(body, _token(body)).status_code == 200
    response = _disconnect()
    assert response.status_code == 200, response.content
    assert response.json() == {"status": "disconnected"}
    provider = LoginProvider.objects.get()
    connector = Connector.objects.get()
    assert provider.enabled is False
    assert connector.enabled is False
    assert provider.disabled_by_platform_at is not None
    assert connector.disabled_by_platform_at is not None
    registration.refresh_from_db()
    assert registration.enabled is True
    event = AuditEvent.objects.get(action="platform_connect.disconnected")
    assert event.object_id == str(registration.pk)
    assert event.changes["login_provider_ids"] == [str(provider.pk)]
    assert event.changes["connector_ids"] == [str(connector.pk)]


def test_disconnect_replayed_jti_is_refused(registration: LTIRegistration) -> None:
    body = _disconnect_body()
    token = _token(body)
    assert _disconnect(body, token).status_code == 200
    assert _error(_disconnect(body, token)) == "replayed"


def test_disconnect_for_unknown_registration_is_refused(registration: LTIRegistration) -> None:
    body = _body()
    assert _post(body, _token(body)).status_code == 200
    response = _disconnect(token=_token(_disconnect_body(), aud="some-other-client"))
    assert response.status_code == 401
    assert _error(response) == "invalid_assertion"
    assert Connector.objects.get().enabled is True
    assert LoginProvider.objects.get().enabled is True


def test_disconnect_refuses_a_base_url_for_another_site(registration: LTIRegistration) -> None:
    body = _body()
    assert _post(body, _token(body)).status_code == 200
    other = _disconnect_body("https://other.example.edu")
    response = _disconnect(other)
    assert response.status_code == 400
    assert _error(response) == "base_url_mismatch"
    assert Connector.objects.get().enabled is True


def test_disconnect_leaves_institutional_sso_enabled(registration: LTIRegistration) -> None:
    sso = LoginProvider.objects.create(
        kind="oidc",
        name="Campus OIDC",
        issuer="https://idp.example.edu",
        client_id="campus-oidc-client",
        enabled=True,
    )
    registration.login_provider = sso
    registration.save(update_fields=["login_provider", "updated_at"])
    assert _disconnect().status_code == 200
    sso.refresh_from_db()
    assert sso.enabled is True


def test_disconnect_leaves_a_moodle_core_provider_enabled(registration: LTIRegistration) -> None:
    """A Moodle 5.3+ core provider is not turned off by a disconnect, though a moodle one is.

    The core OAuth client is managed by the Moodle site admin, so the plugin's notice does not
    switch it off. This pins that choice; the moodle_core kind is out of scope for disconnect.
    """
    core = _pair_moodle_core(registration)
    assert _disconnect().status_code == 200
    core.refresh_from_db()
    assert core.enabled is True
    assert core.disabled_by_platform_at is None


def test_reconnect_after_disconnect_enables_the_pair_again(registration: LTIRegistration) -> None:
    body = _body()
    assert _post(body, _token(body)).status_code == 200
    assert _disconnect().status_code == 200
    rotated = _body(ws_token="rotated-after-disconnect-0123456")
    response = _post(rotated, _token(rotated))
    assert response.status_code == 200, response.content
    assert LoginProvider.objects.get().enabled is True
    assert Connector.objects.get().enabled is True
    assert LoginProvider.objects.get().disabled_by_platform_at is None
    assert Connector.objects.get().disabled_by_platform_at is None


def test_second_disconnect_keeps_the_marker_so_reconnect_enables_again(
    registration: LTIRegistration,
) -> None:
    body = _body()
    assert _post(body, _token(body)).status_code == 200
    assert _disconnect().status_code == 200
    assert _disconnect().status_code == 200
    assert LoginProvider.objects.get().disabled_by_platform_at is not None
    assert Connector.objects.get().disabled_by_platform_at is not None
    rotated = _body(ws_token="rotated-after-second-disconnect")
    assert _post(rotated, _token(rotated)).status_code == 200
    assert LoginProvider.objects.get().enabled is True
    assert Connector.objects.get().enabled is True


def test_reconnect_enables_again_after_the_audit_log_is_purged(
    registration: LTIRegistration,
) -> None:
    body = _body()
    assert _post(body, _token(body)).status_code == 200
    assert _disconnect().status_code == 200
    # The retention purge deletes audit rows in bulk; the re-enable must not depend on them.
    AuditEvent.objects.all().delete()
    rotated = _body(ws_token="rotated-after-audit-purge-0123")
    assert _post(rotated, _token(rotated)).status_code == 200
    assert LoginProvider.objects.get().enabled is True
    assert Connector.objects.get().enabled is True


def _admin_save_enabled(
    admin_client: Client,
    provider: LoginProvider,
    connector: Connector,
    registration: LTIRegistration,
    *,
    enabled: bool,
) -> None:
    """Save both rows through their admin change forms, as staff do, with ``enabled`` set."""
    flag = {"enabled": "on"} if enabled else {}
    provider_url = reverse("admin:identity_loginprovider_change", args=[provider.pk])
    provider_res = admin_client.post(
        provider_url,
        {
            "name": provider.name,
            "kind": provider.kind,
            "base_url": provider.base_url,
            "internal_base_url": "",
            "issuer": "",
            "discovery_url": "",
            "scopes": "",
            "client_id": provider.client_id,
            "client_secret_env": "",
            **flag,
        },
    )
    assert provider_res.status_code == 302, provider_res.content[:2000]
    connector_url = reverse("admin:connectors_connector_change", args=[connector.pk])
    connector_res = admin_client.post(
        connector_url,
        {
            "name": connector.name,
            "kind": connector.kind,
            "base_url": connector.base_url,
            "internal_base_url": "",
            "external_account_id": "",
            "client_id": "",
            "client_secret_env": "",
            "login_provider": str(provider.pk),
            "registration": str(registration.pk),
            "sync_interval": "06:00:00",
            "auto_track_launched_courses": "on",
            "create_course_spaces": "on",
            "create_group_spaces": "on",
            "course_staff_manage_spaces": "on",
            **flag,
        },
    )
    assert connector_res.status_code == 302, connector_res.content[:2000]


def test_staff_enable_then_disable_after_disconnect_stays_off_after_reconnect(
    registration: LTIRegistration, admin_client: Client
) -> None:
    body = _body()
    assert _post(body, _token(body)).status_code == 200
    assert _disconnect().status_code == 200
    provider = LoginProvider.objects.get()
    connector = Connector.objects.get()
    # Staff can see the marker on both change forms, so a row turned off by Moodle is visible.
    for url in (
        reverse("admin:identity_loginprovider_change", args=[provider.pk]),
        reverse("admin:connectors_connector_change", args=[connector.pk]),
    ):
        page = admin_client.get(url)
        assert page.status_code == 200
        assert b"field-disabled_by_platform_at" in page.content
    _admin_save_enabled(admin_client, provider, connector, registration, enabled=True)
    provider.refresh_from_db()
    connector.refresh_from_db()
    assert provider.enabled is True
    assert provider.disabled_by_platform_at is None
    assert connector.enabled is True
    assert connector.disabled_by_platform_at is None
    _admin_save_enabled(admin_client, provider, connector, registration, enabled=False)
    rotated = _body(ws_token="rotated-after-staff-disable-456")
    assert _post(rotated, _token(rotated)).status_code == 200
    provider.refresh_from_db()
    connector.refresh_from_db()
    assert provider.enabled is False
    assert connector.enabled is False


def test_disconnect_without_the_action_is_refused(registration: LTIRegistration) -> None:
    body = _body()
    assert _post(body, _token(body)).status_code == 200
    unnamed = _disconnect_body(action=None)
    response = _disconnect(unnamed)
    assert response.status_code == 400
    assert _error(response) == "invalid_payload"
    assert LoginProvider.objects.get().enabled is True
    assert Connector.objects.get().enabled is True


def test_connect_body_that_names_an_action_is_refused(registration: LTIRegistration) -> None:
    for action in ("disconnect", "connect"):
        body = _body(action=action)
        response = _post(body, _token(body))
        assert response.status_code == 400, action
        assert _error(response) == "invalid_payload", action
    assert not Connector.objects.exists()
    assert not LoginProvider.objects.exists()


def test_disconnect_leaves_a_provider_that_another_registration_uses(
    registration: LTIRegistration,
) -> None:
    body = _body()
    assert _post(body, _token(body)).status_code == 200
    provider = LoginProvider.objects.get()
    LTIRegistration.objects.create(
        issuer=ISSUER,
        client_id="second-platform-client",
        auth_login_url=f"{ISSUER}/mod/lti/auth.php",
        auth_token_url=f"{ISSUER}/mod/lti/token.php",
        platform_jwks_url=f"{ISSUER}/mod/lti/certs.php",
        source=LTIRegistration.Source.DYNAMIC,
        login_provider=provider,
        enabled=True,
    )
    assert _disconnect().status_code == 200
    provider.refresh_from_db()
    assert provider.enabled is True
    assert provider.disabled_by_platform_at is None
    # The connector belongs to this registration only, so it is still turned off.
    assert Connector.objects.get().enabled is False


def test_disconnect_turns_off_a_provider_that_only_a_disabled_registration_points_at(
    registration: LTIRegistration,
) -> None:
    body = _body()
    assert _post(body, _token(body)).status_code == 200
    provider = LoginProvider.objects.get()
    # A re-registration leaves the superseded row pointing at the provider. It is disabled, so it
    # signs nobody in and must not keep the provider on.
    LTIRegistration.objects.create(
        issuer=ISSUER,
        client_id="superseded-platform-client",
        auth_login_url=f"{ISSUER}/mod/lti/auth.php",
        auth_token_url=f"{ISSUER}/mod/lti/token.php",
        platform_jwks_url=f"{ISSUER}/mod/lti/certs.php",
        source=LTIRegistration.Source.DYNAMIC,
        login_provider=provider,
        enabled=False,
    )
    assert _disconnect().status_code == 200
    provider.refresh_from_db()
    assert provider.enabled is False
    assert provider.disabled_by_platform_at is not None


def test_disconnect_of_a_pending_registration_leaves_its_provider_on(
    registration: LTIRegistration,
) -> None:
    body = _body()
    assert _post(body, _token(body)).status_code == 200
    registration.enabled = False
    registration.save(update_fields=["enabled", "updated_at"])
    assert _disconnect().status_code == 200
    assert LoginProvider.objects.get().enabled is True


def test_push_keeps_a_provider_that_staff_disabled_without_a_disconnect(
    registration: LTIRegistration,
) -> None:
    body = _body()
    assert _post(body, _token(body)).status_code == 200
    LoginProvider.objects.update(enabled=False)
    rotated = _body(ws_token="rotated-after-staff-disable-012")
    assert _post(rotated, _token(rotated)).status_code == 200
    assert LoginProvider.objects.get().enabled is False


NUDGE_URL = "/lti/platform/nudge/"


def _nudge_body(
    course_id: str | None = "42",
    reason: str = "enrolment",
    base_url: str = ISSUER,
    action: str | None = "nudge",
) -> bytes:
    data: dict[str, Any] = {"base_url": base_url, "reason": reason}
    if action is not None:
        data["action"] = action
    if course_id is not None:
        data["course_id"] = course_id
    return json.dumps(data).encode()


def _nudge(body: bytes | None = None) -> Any:
    payload = _nudge_body() if body is None else body
    return _post(payload, _token(payload), NUDGE_URL)


def _queued_nudges() -> list[SyncJob]:
    return list(SyncJob.objects.filter(reason=SyncJob.Reason.NUDGE, status="queued"))


@pytest.fixture
def connected(registration: LTIRegistration) -> Connector:
    """A paired Moodle connector with one tracked course, Moodle course id 42."""
    body = _body()
    assert _post(body, _token(body)).status_code == 200
    connector = Connector.objects.get()
    Course.objects.create(connector=connector, external_id="42", tracked=True)
    return connector


def test_nudge_without_an_assertion_is_refused(connected: Connector) -> None:
    response = Client().post(NUDGE_URL, data=_nudge_body(), content_type="application/json")
    assert (response.status_code, _error(response)) == (401, "missing_assertion")
    assert not _queued_nudges()


def test_nudge_signed_by_another_key_is_refused(connected: Connector) -> None:
    body = _nudge_body()
    response = _post(body, _token(body, _key=_OTHER), NUDGE_URL)
    assert (response.status_code, _error(response)) == (401, "bad_signature")
    assert not _queued_nudges()


def test_replayed_nudge_is_refused(connected: Connector) -> None:
    body = _nudge_body()
    token = _token(body)
    assert _post(body, token, NUDGE_URL).status_code == 200
    response = _post(body, token, NUDGE_URL)
    assert (response.status_code, _error(response)) == (401, "replayed")


def test_a_burst_of_nudges_queues_one_course_sync_after_a_delay(connected: Connector) -> None:
    course = Course.objects.get(external_id="42")
    for _ in range(3):
        response = _nudge()
        assert response.status_code == 200
        assert response.json() == {"status": "nudged"}
    jobs = _queued_nudges()
    assert [job.course_id for job in jobs] == [course.pk]
    assert jobs[0].connector_id == connected.pk
    assert timedelta(seconds=30) < jobs[0].not_before - timezone.now() <= timedelta(seconds=60)


def test_a_nudge_queues_only_the_course_it_names(connected: Connector) -> None:
    other = Course.objects.create(connector=connected, external_id="43", tracked=True)
    assert _nudge().status_code == 200
    assert [job.course_id for job in _queued_nudges()] == [Course.objects.get(external_id="42").pk]
    assert other.pk not in [job.course_id for job in _queued_nudges()]


def test_a_nudge_for_an_untracked_or_unknown_course_queues_nothing(connected: Connector) -> None:
    Course.objects.create(connector=connected, external_id="44", tracked=False)
    for course_id in ("44", "999"):
        assert _nudge(_nudge_body(course_id=course_id)).status_code == 200
    assert not _queued_nudges()


def test_a_cohort_nudge_queues_one_catalogue_job_for_site_groups(connected: Connector) -> None:
    for _ in range(2):
        response = _nudge(_nudge_body(course_id=None, reason="cohort"))
        assert response.status_code == 200
    jobs = _queued_nudges()
    assert len(jobs) == 1
    assert jobs[0].course_id is None
    assert jobs[0].program_id is None
    assert jobs[0].connector_id == connected.pk


def test_a_nudge_for_a_disabled_connector_queues_nothing(connected: Connector) -> None:
    Connector.objects.filter(pk=connected.pk).update(enabled=False)
    assert _nudge().status_code == 200
    assert not _queued_nudges()


def test_a_nudge_for_a_pending_registration_is_refused(
    connected: Connector, registration: LTIRegistration
) -> None:
    LTIRegistration.objects.filter(pk=registration.pk).update(enabled=False)
    response = _nudge()
    assert (response.status_code, _error(response)) == (409, "pending_approval")
    assert not _queued_nudges()


def test_a_nudge_with_a_bad_payload_is_refused(connected: Connector) -> None:
    cases = [
        (_nudge_body(base_url="https://other.example.edu"), "base_url_mismatch"),
        (_nudge_body(reason="roles"), "invalid_payload"),
        (_nudge_body(course_id=None, reason="enrolment"), "invalid_payload"),
        (_nudge_body(course_id="4x2"), "invalid_payload"),
        (_nudge_body(action=None), "invalid_payload"),
        (_nudge_body(action="disconnect"), "invalid_payload"),
    ]
    for body, code in cases:
        response = _nudge(body)
        assert _error(response) == code, body
        assert response.status_code == 400, body
    assert not _queued_nudges()


def test_nudge_bodies_are_refused_by_connect_and_disconnect(connected: Connector) -> None:
    body = _nudge_body()
    connect = _post(body, _token(body))
    assert (connect.status_code, _error(connect)) == (400, "invalid_payload")
    disconnect = _disconnect(body)
    assert (disconnect.status_code, _error(disconnect)) == (400, "invalid_payload")
    assert Connector.objects.get().enabled is True


def test_push_and_disconnect_bodies_are_refused_by_nudge(connected: Connector) -> None:
    for body in (_disconnect_body(), _body()):
        response = _nudge(body)
        assert (response.status_code, _error(response)) == (400, "invalid_payload")
    assert not _queued_nudges()


def test_nudges_are_throttled_without_blocking_a_connect_push(
    connected: Connector, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = int(time.time())
    monkeypatch.setattr(platform_connect.time, "time", lambda: 1_700_000_000.0)
    for _ in range(platform_connect.NUDGE_ATTEMPTS):
        body = _nudge_body()
        assert _post(body, _token(body, iat=now, exp=now + 120), NUDGE_URL).status_code == 200
    body = _nudge_body()
    response = _post(body, _token(body, iat=now, exp=now + 120), NUDGE_URL)
    assert (response.status_code, _error(response)) == (429, "rate_limited")
    push = _body()
    assert _post(push, _token(push, iat=now, exp=now + 120)).status_code == 200
