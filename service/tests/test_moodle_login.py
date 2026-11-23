"""Tests for the Moodle (local_oauth2) login adapter."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from jwt.algorithms import RSAAlgorithm

from engage.identity.adapters import MoodleOAuthAdapter, MoodleOAuthError, get_adapter
from engage.identity.models import LoginProvider, OAuthAttempt, ProviderAccount
from engage.lti.models import LTIDeployment, LTIIdentity, LTIRegistration, PendingLaunch
from engage.organizations.models import Membership, Organization

User = get_user_model()
BASE = "https://moodle.example.edu"
CLIENT_ID = "engage-client"
REDIRECT = "https://engage.example.edu/auth/callback/x/"
VERIFIER = "v" * 64
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
)
FIXTURES = Path(__file__).parent / "fixtures" / "moodle"

Responder = Callable[..., tuple[int, bytes]]


@pytest.fixture(scope="module")
def signing_key() -> rsa.RSAPrivateKey:
    """Generate an RSA key used to sign test id_tokens."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def jwks(signing_key: rsa.RSAPrivateKey) -> dict[str, Any]:
    """Return the public key set the stub serves at jwks.php."""
    jwk = json.loads(RSAAlgorithm.to_jwk(signing_key.public_key()))
    jwk.update({"kid": "k1", "use": "sig", "alg": "RS256"})
    return {"keys": [jwk]}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """Isolate the JWKS cache between tests."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def provider(db: None, monkeypatch: pytest.MonkeyPatch) -> LoginProvider:
    """Create an enabled Moodle provider whose secret comes from the environment."""
    monkeypatch.setenv("TEST_MOODLE_SECRET", "s3cret-value")
    return LoginProvider.objects.create(
        kind="moodle",
        name="Moodle",
        base_url=BASE,
        client_id=CLIENT_ID,
        client_secret_env="TEST_MOODLE_SECRET",
    )


def make_id_token(key: rsa.RSAPrivateKey, **overrides: Any) -> str:
    """Sign an id_token shaped like the spike sample."""
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": BASE,
        "aud": CLIENT_ID,
        "sub": "4",
        "iat": now,
        "exp": now + 3600,
        "nonce": CHALLENGE,
        "preferred_username": "learner4",
        "email_verified": True,
    }
    claims.update({k: v for k, v in overrides.items() if v is not None})
    for name, value in overrides.items():
        if value is None:
            claims.pop(name, None)
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


def stub_moodle(
    id_token: str | None,
    jwks: dict[str, Any],
    *,
    userinfo: dict[str, Any] | None = None,
    token_status: int = 200,
    calls: list[tuple[str, str, dict[str, Any]]] | None = None,
) -> Responder:
    """Build a replacement for the adapter's HTTP helper."""
    info = (
        userinfo
        if userinfo is not None
        else {
            "sub": "4",
            "name": "Learner Four",
            "preferred_username": "learner4",
            "email": "learner4@example.edu",
        }
    )

    def respond(method: str, url: str, **kwargs: Any) -> tuple[int, bytes]:
        if calls is not None:
            calls.append((method, url, kwargs))
        if url.endswith("/token.php"):
            body: dict[str, Any] = {"access_token": "opaque", "token_type": "Bearer"}
            if id_token is not None:
                body["id_token"] = id_token
            return token_status, json.dumps(body).encode()
        if url.endswith("/jwks.php"):
            return 200, json.dumps(jwks).encode()
        if url.endswith("/userinfo.php"):
            return 200, json.dumps(info).encode()
        raise AssertionError(url)

    return respond


def test_get_adapter_dispatches_on_kind(provider: LoginProvider) -> None:
    """get_adapter returns the Moodle adapter for kind moodle."""
    assert isinstance(get_adapter(provider), MoodleOAuthAdapter)


def test_authorize_url_has_pkce_and_local_oauth2_path(provider: LoginProvider) -> None:
    """The authorize URL targets login.php and carries PKCE S256, state and scopes."""
    url = MoodleOAuthAdapter(provider).authorize_url("st4te", CHALLENGE, REDIRECT)
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{BASE}/local/oauth2/login.php"
    assert query["response_type"] == ["code"]
    assert query["code_challenge"] == [CHALLENGE]
    assert query["code_challenge_method"] == ["S256"]
    assert query["state"] == ["st4te"]
    assert query["scope"] == ["openid profile email"]
    assert query["client_id"] == [CLIENT_ID]
    assert query["nonce"] == [CHALLENGE]
    assert "client_secret" not in query

    explicit_nonce_url = MoodleOAuthAdapter(provider).authorize_url(
        "state", CHALLENGE, REDIRECT, nonce="explicit-nonce"
    )
    assert parse_qs(urlsplit(explicit_nonce_url).query)["nonce"] == ["explicit-nonce"]


def test_exchange_happy_path(
    provider: LoginProvider, signing_key: rsa.RSAPrivateKey, jwks: dict[str, Any]
) -> None:
    """The verified id_token gives sub; userinfo only supplies display data."""
    calls: list[tuple[str, str, dict[str, Any]]] = []
    responder = stub_moodle(make_id_token(signing_key), jwks, calls=calls)
    with patch("engage.identity.adapters.moodle._http", responder):
        profile = MoodleOAuthAdapter(provider).exchange("code", VERIFIER, REDIRECT)
    assert profile.external_user_id == "4"
    assert profile.name == "Learner Four"
    assert profile.email == "learner4@example.edu"
    token_call = next(c for c in calls if c[1].endswith("/token.php"))
    form = token_call[2]["data"]
    assert form["code_verifier"] == VERIFIER
    assert form["client_secret"] == "s3cret-value"
    assert form["grant_type"] == "authorization_code"


def test_exchange_accepts_explicit_expected_nonce(
    provider: LoginProvider, signing_key: rsa.RSAPrivateKey, jwks: dict[str, Any]
) -> None:
    """An explicit nonce seam overrides the legacy PKCE-derived nonce expectation."""
    token = make_id_token(signing_key, nonce="explicit-nonce")
    with patch("engage.identity.adapters.moodle._http", stub_moodle(token, jwks)):
        profile = MoodleOAuthAdapter(provider).exchange(
            "code", VERIFIER, REDIRECT, expected_nonce="explicit-nonce"
        )

    assert profile.external_user_id == "4"


def test_non_numeric_sub_is_an_opaque_string(
    provider: LoginProvider, signing_key: rsa.RSAPrivateKey, jwks: dict[str, Any]
) -> None:
    """A non-numeric subject is accepted unchanged."""
    token = make_id_token(signing_key, sub="abc-123")
    info = {"sub": "abc-123", "name": "X"}
    with patch("engage.identity.adapters.moodle._http", stub_moodle(token, jwks, userinfo=info)):
        profile = MoodleOAuthAdapter(provider).exchange("code", VERIFIER, REDIRECT)
    assert profile.external_user_id == "abc-123"


def test_email_verified_is_never_used(
    provider: LoginProvider, signing_key: rsa.RSAPrivateKey, jwks: dict[str, Any]
) -> None:
    """The Profile has no verified-email notion, so nothing can link on it."""
    with patch(
        "engage.identity.adapters.moodle._http",
        stub_moodle(make_id_token(signing_key), jwks),
    ):
        profile = MoodleOAuthAdapter(provider).exchange("code", VERIFIER, REDIRECT)
    assert not hasattr(profile, "email_verified")


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": "someone-else"},
        {"iss": "https://evil.example.edu"},
        {"iss": BASE + ".attacker.io"},
        {"exp": int(time.time()) - 3600},
        {"nonce": "different"},
        {"nonce": None},
        {"sub": None},
    ],
)
def test_exchange_rejects_bad_id_token_claims(
    provider: LoginProvider,
    signing_key: rsa.RSAPrivateKey,
    jwks: dict[str, Any],
    overrides: dict[str, Any],
) -> None:
    """Wrong aud, iss, expiry, nonce or a missing sub is refused."""
    token = make_id_token(signing_key, **overrides)
    with (
        patch("engage.identity.adapters.moodle._http", stub_moodle(token, jwks)),
        pytest.raises(MoodleOAuthError),
    ):
        MoodleOAuthAdapter(provider).exchange("code", VERIFIER, REDIRECT)


def test_exchange_rejects_tampered_signature(
    provider: LoginProvider, signing_key: rsa.RSAPrivateKey, jwks: dict[str, Any]
) -> None:
    """A token signed by another key fails verification."""
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = make_id_token(other)
    with (
        patch("engage.identity.adapters.moodle._http", stub_moodle(token, jwks)),
        pytest.raises(MoodleOAuthError),
    ):
        MoodleOAuthAdapter(provider).exchange("code", VERIFIER, REDIRECT)


def test_exchange_rejects_payload_swap(
    provider: LoginProvider, signing_key: rsa.RSAPrivateKey, jwks: dict[str, Any]
) -> None:
    """Replacing the payload of a valid token breaks the signature."""
    head, _, sig = make_id_token(signing_key).split(".")
    now = int(time.time())
    payload = {"iss": BASE, "aud": CLIENT_ID, "sub": "1", "exp": now + 99, "nonce": CHALLENGE}
    forged_payload = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    token = f"{head}.{forged_payload}.{sig}"
    with (
        patch("engage.identity.adapters.moodle._http", stub_moodle(token, jwks)),
        pytest.raises(MoodleOAuthError),
    ):
        MoodleOAuthAdapter(provider).exchange("code", VERIFIER, REDIRECT)


def test_exchange_rejects_alg_none_and_hs256(provider: LoginProvider, jwks: dict[str, Any]) -> None:
    """Algorithm confusion (none, HS256) is refused."""
    claims = {
        "iss": BASE,
        "aud": CLIENT_ID,
        "sub": "4",
        "exp": int(time.time()) + 99,
        "nonce": CHALLENGE,
    }
    for token in (
        jwt.encode(claims, None, algorithm="none", headers={"kid": "k1"}),
        jwt.encode(claims, "x" * 40, algorithm="HS256", headers={"kid": "k1"}),
    ):
        with (
            patch("engage.identity.adapters.moodle._http", stub_moodle(token, jwks)),
            pytest.raises(MoodleOAuthError),
        ):
            MoodleOAuthAdapter(provider).exchange("code", VERIFIER, REDIRECT)


def test_exchange_requires_id_token(provider: LoginProvider, jwks: dict[str, Any]) -> None:
    """A token response without an id_token is an error."""
    with (
        patch("engage.identity.adapters.moodle._http", stub_moodle(None, jwks)),
        pytest.raises(MoodleOAuthError, match="id_token"),
    ):
        MoodleOAuthAdapter(provider).exchange("code", VERIFIER, REDIRECT)


def test_exchange_rejects_token_endpoint_error(
    provider: LoginProvider, signing_key: rsa.RSAPrivateKey, jwks: dict[str, Any]
) -> None:
    """A non-200 token response is an error."""
    responder = stub_moodle(make_id_token(signing_key), jwks, token_status=400)
    with patch("engage.identity.adapters.moodle._http", responder), pytest.raises(MoodleOAuthError):
        MoodleOAuthAdapter(provider).exchange("code", VERIFIER, REDIRECT)


def test_userinfo_subject_mismatch_rejected(
    provider: LoginProvider, signing_key: rsa.RSAPrivateKey, jwks: dict[str, Any]
) -> None:
    """Userinfo naming another subject than the id_token is refused."""
    responder = stub_moodle(make_id_token(signing_key), jwks, userinfo={"sub": "99", "name": "X"})
    with patch("engage.identity.adapters.moodle._http", responder), pytest.raises(MoodleOAuthError):
        MoodleOAuthAdapter(provider).exchange("code", VERIFIER, REDIRECT)


def test_missing_secret_is_refused(
    provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the secret env var no request is sent."""
    monkeypatch.delenv("TEST_MOODLE_SECRET")
    with pytest.raises(MoodleOAuthError, match="secret"):
        MoodleOAuthAdapter(provider).exchange("code", VERIFIER, REDIRECT)


def test_rotated_key_triggers_one_refetch(
    provider: LoginProvider, signing_key: rsa.RSAPrivateKey, jwks: dict[str, Any]
) -> None:
    """A kid missing from the cached key set causes a refetch."""
    cache.set(
        MoodleOAuthAdapter(provider)._cache_key(), {"keys": [{**jwks["keys"][0], "kid": "old"}]}
    )
    with patch(
        "engage.identity.adapters.moodle._http", stub_moodle(make_id_token(signing_key), jwks)
    ):
        profile = MoodleOAuthAdapter(provider).exchange("code", VERIFIER, REDIRECT)
    assert profile.external_user_id == "4"


def test_samples_match_the_adapter_assumptions() -> None:
    """The scrubbed spike samples confirm the token and userinfo shapes used."""
    keys = json.loads((FIXTURES / "local_oauth2_token_keys.json").read_text())
    assert {"id_token", "access_token"} <= set(keys["token_response_keys"])
    assert keys["id_token_alg"] == "RS256"
    info = json.loads((FIXTURES / "local_oauth2_userinfo.json").read_text())
    assert info["sub"].isdigit()


@pytest.mark.django_db
def test_lti_only_moodle_user_is_adopted_through_callback(
    client: Client,
    provider: LoginProvider,
    signing_key: rsa.RSAPrivateKey,
    jwks: dict[str, Any],
) -> None:
    """An LTI-only Moodle user is adopted on the OAuth callback; memberships follow."""
    registration = LTIRegistration.objects.create(
        issuer=BASE,
        client_id="lti-client",
        auth_login_url=f"{BASE}/mod/lti/auth.php",
        auth_token_url=f"{BASE}/mod/lti/token.php",
        platform_jwks_url=f"{BASE}/mod/lti/certs.php",
        login_provider=provider,
    )
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="1")
    legacy = User.objects.create_user(email=None, display_name="Legacy")
    LTIIdentity.objects.create(registration=registration, subject="4", user=legacy)
    org = Organization.objects.create(name="Chess", slug="chess")
    Membership.objects.create(
        organization=org, user=legacy, role=Membership.Role.MEMBER, state=Membership.State.ACTIVE
    )
    pending = PendingLaunch.objects.create(
        token_hash="t" * 64,
        correlation_hash="c" * 64,
        registration=registration,
        deployment=deployment,
        subject="4",
        resource_link_id="rl",
        recognized_roles=["Learner"],
        display_name="Legacy",
        expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
    )

    client.get(reverse("identity:login", kwargs={"provider_id": provider.id}))
    session_key = client.session.session_key
    assert session_key is not None
    OAuthAttempt.objects.create(
        provider=provider,
        state_hash=hashlib.sha256(b"st").hexdigest(),
        code_verifier=VERIFIER,
        session_binding=hashlib.sha256(session_key.encode()).hexdigest(),
        pending_launch=pending,
        next_path="/",
        expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
    )
    callback = reverse("identity:callback", kwargs={"provider_id": provider.id})
    with patch(
        "engage.identity.adapters.moodle._http", stub_moodle(make_id_token(signing_key), jwks)
    ):
        response = client.get(f"{callback}?code=c&state=st")

    assert response.status_code == 302
    account = ProviderAccount.objects.get(provider=provider, external_user_id="4")
    identity = LTIIdentity.objects.get(registration=registration, subject="4")
    assert identity.user == account.user
    assert Membership.objects.get(organization=org).user == account.user
    legacy.refresh_from_db()
    assert not legacy.is_active
    # No account was linked or created by email.
    assert ProviderAccount.objects.count() == 1


@pytest.mark.django_db
def test_callback_refuses_a_moodle_account_that_is_not_the_launching_user(
    client: Client,
    provider: LoginProvider,
    signing_key: rsa.RSAPrivateKey,
    jwks: dict[str, Any],
) -> None:
    """OAuth subject 4 cannot complete a launch made by Moodle user 9 (regression, item 16)."""
    registration = LTIRegistration.objects.create(
        issuer=BASE,
        client_id="lti-client",
        auth_login_url=f"{BASE}/mod/lti/auth.php",
        auth_token_url=f"{BASE}/mod/lti/token.php",
        platform_jwks_url=f"{BASE}/mod/lti/certs.php",
        login_provider=provider,
    )
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="1")
    pending = PendingLaunch.objects.create(
        token_hash="u" * 64,
        correlation_hash="d" * 64,
        registration=registration,
        deployment=deployment,
        subject="9",
        resource_link_id="rl",
        recognized_roles=["Learner"],
        display_name="Other",
        expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
    )
    client.get(reverse("identity:login", kwargs={"provider_id": provider.id}))
    session_key = client.session.session_key
    assert session_key is not None
    OAuthAttempt.objects.create(
        provider=provider,
        state_hash=hashlib.sha256(b"st").hexdigest(),
        code_verifier=VERIFIER,
        session_binding=hashlib.sha256(session_key.encode()).hexdigest(),
        pending_launch=pending,
        next_path="/",
        expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
    )
    callback = reverse("identity:callback", kwargs={"provider_id": provider.id})
    with patch(
        "engage.identity.adapters.moodle._http", stub_moodle(make_id_token(signing_key), jwks)
    ):
        response = client.get(f"{callback}?code=c&state=st")

    assert response.status_code == 409
    assert not ProviderAccount.objects.exists()
    assert not LTIIdentity.objects.exists()
    pending.refresh_from_db()
    assert pending.consumed_at is None


@pytest.mark.django_db
@pytest.mark.parametrize("target_ip", ["127.0.0.1", "10.0.0.5", "169.254.169.254"])
@pytest.mark.parametrize("mode", ["pushed", "dynamic"])
def test_pushed_or_dynamic_moodle_login_refuses_internal_ips(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    target_ip: str,
    mode: str,
) -> None:
    """Pushed/dynamic Moodle LoginProviders refuse internal IPs on token, JWKS, and userinfo."""
    from engage.identity.adapters.moodle import _http
    from engage.secret_store import encrypt, generate_key

    settings.DEBUG = False
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = False
    settings.ENGAGE_SECRETS_KEYS = [generate_key()]
    base = f"https://{target_ip}"

    if mode == "pushed":
        lp = LoginProvider.objects.create(
            kind="moodle",
            name=f"Moodle {mode}",
            base_url=base,
            client_id=f"cid-{mode}-{target_ip}",
            client_secret_encrypted=encrypt("s3cret-value"),
        )
    else:
        monkeypatch.setenv("TEST_MOODLE_SECRET", "s3cret-value")
        lp = LoginProvider.objects.create(
            kind="moodle",
            name=f"Moodle {mode}",
            base_url=base,
            client_id=f"cid-{mode}-{target_ip}",
            client_secret_env="TEST_MOODLE_SECRET",
        )
        LTIRegistration.objects.create(
            issuer=base,
            client_id=f"lti-{mode}-{target_ip}",
            auth_login_url=f"{base}/mod/lti/auth.php",
            auth_token_url=f"{base}/mod/lti/token.php",
            platform_jwks_url=f"{base}/mod/lti/certs.php",
            login_provider=lp,
            source=LTIRegistration.Source.DYNAMIC,
        )

    adapter = MoodleOAuthAdapter(lp)
    assert adapter._use_guard is True

    with patch("engage.http_guard._connection_pool") as mock_pool:
        with pytest.raises(MoodleOAuthError, match="host_refused"):
            adapter.exchange("code", VERIFIER, REDIRECT)
        with pytest.raises(MoodleOAuthError, match="host_refused"):
            _http("GET", adapter.jwks_endpoint, guarded=adapter._use_guard)
        with pytest.raises(MoodleOAuthError, match="host_refused"):
            _http(
                "GET",
                adapter.userinfo_endpoint,
                headers={"Authorization": "Bearer tok"},
                guarded=adapter._use_guard,
            )
        assert adapter._fetch_jwks() == {"keys": []}
        assert adapter._fetch_userinfo("tok", "4") == {}
        assert mock_pool.call_count == 0


@pytest.mark.django_db
def test_moodle_login_with_internal_base_url_bypasses_guard(
    settings: Any,
    signing_key: rsa.RSAPrivateKey,
    jwks: dict[str, Any],
) -> None:
    """Explicit internal_base_url bypasses guarded_request for pushed/dynamic LoginProviders."""
    from unittest.mock import MagicMock

    from engage.secret_store import encrypt, generate_key

    settings.ENGAGE_SECRETS_KEYS = [generate_key()]
    lp = LoginProvider.objects.create(
        kind="moodle",
        name="Moodle Internal",
        base_url=BASE,
        internal_base_url="https://moodle.internal",
        client_id=CLIENT_ID,
        client_secret_encrypted=encrypt("s3cret-value"),
    )
    LTIRegistration.objects.create(
        issuer=BASE,
        client_id="lti-internal",
        auth_login_url=f"{BASE}/mod/lti/auth.php",
        auth_token_url=f"{BASE}/mod/lti/token.php",
        platform_jwks_url=f"{BASE}/mod/lti/certs.php",
        login_provider=lp,
        source=LTIRegistration.Source.DYNAMIC,
    )
    adapter = MoodleOAuthAdapter(lp)
    assert adapter._use_guard is False

    token_body = json.dumps(
        {
            "access_token": "opaque",
            "token_type": "Bearer",
            "id_token": make_id_token(signing_key),
        }
    ).encode()
    jwks_body = json.dumps(jwks).encode()
    userinfo_body = json.dumps(
        {
            "sub": "4",
            "name": "Learner Four",
            "preferred_username": "learner4",
            "email": "learner4@example.edu",
        }
    ).encode()

    def fake_requests_request(method: str, url: str, **_kwargs: Any) -> MagicMock:
        resp = MagicMock()
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        resp.status_code = 200
        if url.endswith("/token.php"):
            resp.iter_content.return_value = [token_body]
        elif url.endswith("/jwks.php"):
            resp.iter_content.return_value = [jwks_body]
        elif url.endswith("/userinfo.php"):
            resp.iter_content.return_value = [userinfo_body]
        else:
            raise AssertionError(f"Unexpected URL: {url}")
        return resp

    with (
        patch("engage.identity.adapters.moodle.guarded_request") as mock_guard,
        patch(
            "engage.identity.adapters.moodle.requests.request",
            side_effect=fake_requests_request,
        ) as mock_req,
    ):
        profile = adapter.exchange("code", VERIFIER, REDIRECT)

    assert profile.external_user_id == "4"
    assert mock_guard.call_count == 0
    assert [call.args[1] for call in mock_req.call_args_list] == [
        "https://moodle.internal/local/oauth2/token.php",
        "https://moodle.internal/local/oauth2/jwks.php",
        "https://moodle.internal/local/oauth2/userinfo.php",
    ]
