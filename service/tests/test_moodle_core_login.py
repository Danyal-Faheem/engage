"""Tests for the Moodle 5.3+ core OAuth 2 login adapter (kind ``moodle_core``).

The fake stands in for Moodle core: it issues the access token from the token endpoint and answers
the preferences check the way the live server does (checked against the verified live 5.3.1 run:
200 for the token's own user, 403 for another user, 401 for a token it did not issue).
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from engage.identity.adapters import MoodleCoreOAuthAdapter, MoodleCoreOAuthError, get_adapter
from engage.identity.adapters.base import Profile
from engage.identity.adapters.moodle_core import PREFERENCES_PATH, SCOPE, TOKEN_PATH
from engage.identity.models import LoginProvider, OAuthAttempt, ProviderAccount
from engage.identity.services import resolve_provider_user

BASE = "https://moodle.example.edu"
CLIENT_ID = "3ffc2e0afc3af53187759b7edac1036a"
REDIRECT = "https://engage.example.edu/identity/callback/x/"
VERIFIER = "v" * 64
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
)
SERVER_KEY = "server-side-test-signing-key-0123456789"
SECRET_ENV = "TEST_MOODLE_CORE_SECRET"
SECRET_VALUE = "core-secret-value-0123456789"

Responder = Callable[..., tuple[int, bytes]]


class FakeCore:
    """Moodle core as the adapter sees it: a token endpoint and the preferences check."""

    def __init__(self, user_id: int = 4) -> None:
        """Create the fake for one user.

        Args:
            user_id: The Moodle user the next token is issued to.
        """
        self.user_id = user_id
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.token_status = 200
        self.token_overrides: dict[str, Any] = {}
        self.omit_access_token = False

    def issue(self, **overrides: Any) -> str:
        """Sign an access token the way the server does, with the server's own key.

        Args:
            **overrides: Claims to replace, or ``None`` values to drop.

        Returns:
            The compact JWT.
        """
        now = int(time.time())
        claims: dict[str, Any] = {
            "aud": CLIENT_ID,
            "exp": now + 3600,
            "iat": now,
            "nbf": now,
            "jti": uuid.uuid4().hex,
            "scopes": [SCOPE],
            "sub": str(self.user_id),
        }
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, SERVER_KEY, algorithm="HS256")

    def __call__(self, method: str, url: str, **kwargs: Any) -> tuple[int, bytes]:
        """Answer one request the way Moodle core would.

        Args:
            method: HTTP method.
            url: Absolute URL.
            **kwargs: The adapter's request options.

        Returns:
            The status code and body.

        Raises:
            AssertionError: For a URL the fake does not know.
        """
        self.calls.append((method, url, kwargs))
        if url.endswith(TOKEN_PATH):
            if self.token_status != 200:
                return self.token_status, json.dumps({"error": "invalid_grant"}).encode()
            if self.omit_access_token:
                return 200, json.dumps({"token_type": "Bearer"}).encode()
            token = self.issue(**self.token_overrides)
            body = {
                "access_token": token,
                "token_type": "Bearer",
                "expires_in": 3600,
                "refresh_token": "r",
            }
            return 200, json.dumps(body).encode()
        if "/r.php/api/rest/v2/user/" in url and url.endswith("/preferences"):
            return self._preferences(url, kwargs["headers"]["Authorization"])
        raise AssertionError(url)

    def _preferences(self, url: str, authorization: str) -> tuple[int, bytes]:
        """Answer the identity check: the token must be genuine and name the user in the URL.

        Args:
            url: The preferences URL, which names the user.
            authorization: The ``Authorization`` header.

        Returns:
            200 for the token's own user, 403 for another user, 401 for a forged token.
        """
        token = authorization.removeprefix("Bearer ")
        try:
            claims = jwt.decode(
                token,
                SERVER_KEY,
                algorithms=["HS256"],
                options={"require": ["exp"], "verify_aud": False},
            )
        except jwt.PyJWTError:
            return 401, b'{"error":"access_denied"}'
        wanted = url.split("/r.php/api/rest/v2/user/")[1].split("/")[0]
        if wanted != str(claims.get("sub")):
            return 403, b'{"message":"You do not have permission to view or edit preferences."}'
        return 200, b'{"_lastloaded": 1}'

    def calls_to(self, suffix: str) -> list[tuple[str, str, dict[str, Any]]]:
        """Return the recorded calls whose URL ends with ``suffix``.

        Args:
            suffix: The URL ending to match.

        Returns:
            The matching calls, in order.
        """
        return [call for call in self.calls if call[1].endswith(suffix)]


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """Isolate cache state between tests."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def secret(monkeypatch: pytest.MonkeyPatch) -> str:
    """Provide the client secret through the environment, as staff configure it."""
    monkeypatch.setenv(SECRET_ENV, SECRET_VALUE)
    return SECRET_VALUE


@pytest.fixture
def provider(db: None, secret: str) -> LoginProvider:
    """Create an enabled Moodle core provider."""
    return LoginProvider.objects.create(
        kind="moodle_core",
        name="Moodle",
        base_url=BASE,
        client_id=CLIENT_ID,
        client_secret_env=SECRET_ENV,
    )


def _exchange(adapter: MoodleCoreOAuthAdapter) -> Profile:
    return adapter.exchange("the-code", VERIFIER, REDIRECT)


def test_get_adapter_dispatches_on_kind(provider: LoginProvider) -> None:
    assert isinstance(get_adapter(provider), MoodleCoreOAuthAdapter)


def test_authorize_url_uses_core_routes_pkce_and_the_identity_scope(
    provider: LoginProvider,
) -> None:
    url = MoodleCoreOAuthAdapter(provider).authorize_url(
        "state-1", CHALLENGE, REDIRECT, nonce="ignored"
    )
    parts = urlsplit(url)
    query = {key: values[0] for key, values in parse_qs(parts.query).items()}
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{BASE}/r.php/oauth2/authorize"
    assert query == {
        "client_id": CLIENT_ID,
        "response_type": "code",
        "redirect_uri": REDIRECT,
        "state": "state-1",
        "scope": SCOPE,
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
    }


def test_exchange_returns_the_subject_the_server_confirmed(provider: LoginProvider) -> None:
    fake = FakeCore(user_id=4)
    with patch("engage.identity.adapters.moodle_core._http", side_effect=fake):
        profile = _exchange(MoodleCoreOAuthAdapter(provider))
    assert profile == Profile(external_user_id="4", username="", email=None, name="")
    ((_, token_url, token_call),) = fake.calls_to(TOKEN_PATH)
    assert token_url == f"{BASE}{TOKEN_PATH}"
    assert token_call["data"] == {
        "grant_type": "authorization_code",
        "code": "the-code",
        "redirect_uri": REDIRECT,
        "client_id": CLIENT_ID,
        "client_secret": SECRET_VALUE,
        "code_verifier": VERIFIER,
    }
    ((method, check_url, check_call),) = fake.calls_to("/preferences")
    assert method == "GET"
    assert check_url == f"{BASE}{PREFERENCES_PATH.format(user='4')}"
    assert check_call["headers"]["Authorization"].startswith("Bearer ")


def test_a_different_user_in_the_check_is_refused(provider: LoginProvider) -> None:
    fake = FakeCore(user_id=4)
    fake.token_overrides = {}

    def swap_subject(method: str, url: str, **kwargs: Any) -> tuple[int, bytes]:
        # The token names user 4, but the check is for another user: the server answers 403.
        if url.endswith("/preferences"):
            url = url.replace("/user/4/", "/user/2/")
        return fake(method, url, **kwargs)

    with patch("engage.identity.adapters.moodle_core._http", side_effect=swap_subject):
        with pytest.raises(MoodleCoreOAuthError, match="did not confirm"):
            _exchange(MoodleCoreOAuthAdapter(provider))


def test_a_forged_token_fails_the_server_check(provider: LoginProvider) -> None:
    fake = FakeCore(user_id=4)
    forged = jwt.encode(
        {"sub": "4", "aud": CLIENT_ID, "scopes": [SCOPE], "exp": int(time.time()) + 600},
        "not-the-server-key-0123456789abcdef",
        algorithm="HS256",
    )
    fake.token_overrides = {}

    def forge(method: str, url: str, **kwargs: Any) -> tuple[int, bytes]:
        if url.endswith(TOKEN_PATH):
            return 200, json.dumps({"access_token": forged}).encode()
        return fake(method, url, **kwargs)

    with patch("engage.identity.adapters.moodle_core._http", side_effect=forge):
        with pytest.raises(MoodleCoreOAuthError, match="did not confirm"):
            _exchange(MoodleCoreOAuthAdapter(provider))


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"sub": "0"}, "does not name a Moodle user"),
        ({"sub": "abc"}, "does not name a Moodle user"),
        ({"sub": None}, "does not name a Moodle user"),
        ({"aud": "some-other-client"}, "issued to another client"),
        ({"scopes": ["core_course:course:read"]}, "does not grant the identity scope"),
        ({"scopes": None}, "does not grant the identity scope"),
        ({"exp": int(time.time()) - 3600}, "has expired"),
    ],
)
def test_bad_claims_are_refused_before_the_server_check(
    provider: LoginProvider, overrides: dict[str, Any], message: str
) -> None:
    fake = FakeCore(user_id=4)
    fake.token_overrides = overrides
    with patch("engage.identity.adapters.moodle_core._http", side_effect=fake):
        with pytest.raises(MoodleCoreOAuthError, match=message):
            _exchange(MoodleCoreOAuthAdapter(provider))
    assert fake.calls_to("/preferences") == []


def test_an_audience_list_that_names_the_client_is_accepted(provider: LoginProvider) -> None:
    fake = FakeCore(user_id=4)
    fake.token_overrides = {"aud": [CLIENT_ID, "other"]}
    with patch("engage.identity.adapters.moodle_core._http", side_effect=fake):
        assert _exchange(MoodleCoreOAuthAdapter(provider)).external_user_id == "4"


def test_a_token_response_without_an_access_token_is_refused(provider: LoginProvider) -> None:
    fake = FakeCore()
    fake.omit_access_token = True
    with patch("engage.identity.adapters.moodle_core._http", side_effect=fake):
        with pytest.raises(MoodleCoreOAuthError, match="did not contain an access token"):
            _exchange(MoodleCoreOAuthAdapter(provider))


def test_an_access_token_that_is_not_a_jwt_is_refused(provider: LoginProvider) -> None:
    def opaque(method: str, url: str, **kwargs: Any) -> tuple[int, bytes]:
        if url.endswith(TOKEN_PATH):
            return 200, json.dumps({"access_token": "opaque-token"}).encode()
        raise AssertionError(url)

    with patch("engage.identity.adapters.moodle_core._http", side_effect=opaque):
        with pytest.raises(MoodleCoreOAuthError, match="not a JWT"):
            _exchange(MoodleCoreOAuthAdapter(provider))


def test_a_rejected_code_is_refused(provider: LoginProvider) -> None:
    fake = FakeCore()
    fake.token_status = 400
    with patch("engage.identity.adapters.moodle_core._http", side_effect=fake):
        with pytest.raises(MoodleCoreOAuthError, match="rejected the authorization code"):
            _exchange(MoodleCoreOAuthAdapter(provider))


def test_a_missing_client_secret_is_refused_before_any_request(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(SECRET_ENV, raising=False)
    provider = LoginProvider.objects.create(
        kind="moodle_core",
        name="Moodle",
        base_url=BASE,
        client_id=CLIENT_ID,
        client_secret_env=SECRET_ENV,
    )
    fake = FakeCore()
    with patch("engage.identity.adapters.moodle_core._http", side_effect=fake):
        with pytest.raises(MoodleCoreOAuthError, match="client secret is not configured"):
            _exchange(MoodleCoreOAuthAdapter(provider))
    assert fake.calls == []


def test_internal_base_url_carries_server_calls_and_public_url_the_browser(
    db: None, secret: str
) -> None:
    provider = LoginProvider.objects.create(
        kind="moodle_core",
        name="Moodle",
        base_url=BASE,
        client_id=CLIENT_ID,
        client_secret_env=SECRET_ENV,
        internal_base_url="http://moodle-web.internal",
    )
    adapter = MoodleCoreOAuthAdapter(provider)
    assert adapter.authorize_url("s", CHALLENGE, REDIRECT).startswith(
        f"{BASE}/r.php/oauth2/authorize?"
    )
    fake = FakeCore(user_id=4)
    with patch("engage.identity.adapters.moodle_core._http", side_effect=fake):
        _exchange(adapter)
    assert fake.calls_to(TOKEN_PATH)[0][1] == f"http://moodle-web.internal{TOKEN_PATH}"
    assert fake.calls_to("/preferences")[0][1].startswith("http://moodle-web.internal/r.php/api/")


def test_launch_subject_is_verified_only_when_it_matches(provider: LoginProvider) -> None:
    adapter = MoodleCoreOAuthAdapter(provider)
    pending = type("Pending", (), {"subject": "4"})()
    assert adapter.verify_launch_subject(Profile("4", "", None, ""), pending) == "verified"  # type: ignore[arg-type]
    assert adapter.verify_launch_subject(Profile("5", "", None, ""), pending) == "mismatch"  # type: ignore[arg-type]


def test_two_learners_and_a_repeat_sign_in_resolve_to_separate_accounts(
    provider: LoginProvider,
) -> None:
    """Profiles without a name or email must not collide on the identity service."""
    users = []
    for user_id in (4, 5, 4):
        fake = FakeCore(user_id=user_id)
        with patch("engage.identity.adapters.moodle_core._http", side_effect=fake):
            profile = _exchange(MoodleCoreOAuthAdapter(provider))
        users.append(resolve_provider_user(provider, profile))
    assert users[0].pk != users[1].pk
    assert users[2].pk == users[0].pk
    assert ProviderAccount.objects.filter(provider=provider).count() == 2


def _sign_in(provider: LoginProvider, user_id: int) -> Client:
    """Run the real login and callback views for one learner, in a fresh browser session."""
    state = uuid.uuid4().hex
    client = Client()
    client.get(reverse("identity:login", kwargs={"provider_id": provider.id}))
    session_key = client.session.session_key
    assert session_key is not None
    OAuthAttempt.objects.create(
        provider=provider,
        state_hash=hashlib.sha256(state.encode()).hexdigest(),
        code_verifier=VERIFIER,
        session_binding=hashlib.sha256(session_key.encode()).hexdigest(),
        next_path="/",
        expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
    )
    callback = reverse("identity:callback", kwargs={"provider_id": provider.id})
    with patch("engage.identity.adapters.moodle_core._http", side_effect=FakeCore(user_id)):
        response = client.get(f"{callback}?code=c&state={state}")
    assert response.status_code == 302
    return client


def test_callback_signs_in_each_learner_through_the_view(provider: LoginProvider) -> None:
    first = _sign_in(provider, 4)
    second = _sign_in(provider, 5)
    again = _sign_in(provider, 4)
    user_model = get_user_model()
    user_ids = [str(c.session["_auth_user_id"]) for c in (first, second, again)]
    assert user_ids[0] != user_ids[1]
    assert user_ids[2] == user_ids[0]
    assert user_model.objects.filter(pk__in=user_ids[:2]).count() == 2
    assert ProviderAccount.objects.filter(provider=provider).count() == 2
