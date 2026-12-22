"""Canvas OAuth login and guarded profile enrichment tests."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from engage.http_guard import GuardedResponse, GuardError
from engage.identity.adapters import CanvasOAuthAdapter, CanvasOAuthError, get_adapter
from engage.identity.models import LoginProvider, OAuthAttempt, ProviderAccount
from engage.lti.models import (
    LaunchGrant,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    PendingLaunch,
)
from engage.lti.services import CORRELATION_COOKIE, _digest, append_correlation_binding
from engage.organizations.models import Membership, Organization
from engage.secret_store import encrypt, generate_key

User = get_user_model()
BASE = "https://school.instructure.com"
CLIENT_ID = "canvas-client"
REDIRECT = "https://engage.example.edu/auth/callback/canvas/"


@pytest.fixture
def provider(db: None, monkeypatch: pytest.MonkeyPatch) -> LoginProvider:
    """Create a Canvas provider with an environment-backed client secret."""
    monkeypatch.setenv("CANVAS_TEST_SECRET", "canvas-secret")
    return LoginProvider.objects.create(
        kind="canvas",
        name="Campus Canvas",
        base_url=BASE,
        client_id=CLIENT_ID,
        client_secret_env="CANVAS_TEST_SECRET",
    )


@pytest.fixture
def dynamic_provider(provider: LoginProvider) -> LoginProvider:
    """Attach a DYNAMIC LTI registration so CanvasOAuthAdapter enables guarded_request."""
    LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="dynamic-canvas-lti",
        auth_login_url=f"{BASE}/api/lti/authorize_redirect",
        auth_token_url=f"{BASE}/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        login_provider=provider,
        source=LTIRegistration.Source.DYNAMIC,
    )
    return provider


def test_canvas_adapter_does_not_use_pkce_and_requests_userinfo_scope(
    provider: LoginProvider,
) -> None:
    """Canvas uses its OAuth authorize route without PKCE parameters."""
    adapter = CanvasOAuthAdapter(provider)
    query = parse_qs(urlsplit(adapter.authorize_url("state", "", REDIRECT)).query)

    assert adapter.uses_pkce is False
    assert query == {
        "client_id": [CLIENT_ID],
        "response_type": ["code"],
        "redirect_uri": [REDIRECT],
        "state": ["state"],
        "scope": ["/auth/userinfo"],
    }
    assert get_adapter(provider).uses_pkce is False


def test_canvas_exchange_uses_token_user_id_and_best_effort_profile(
    dynamic_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The token user ID is immutable and matching profile fields enrich the account."""
    requests: list[tuple[str, str, dict[str, object]]] = []

    def guarded_request(method: str, url: str, **kwargs: object) -> GuardedResponse:
        requests.append((method, url, kwargs))
        if method == "POST":
            form = parse_qs(kwargs["body"].decode())  # type: ignore[union-attr]
            assert form["grant_type"] == ["authorization_code"]
            assert form["code"] == ["auth-code"]
            assert form["redirect_uri"] == [REDIRECT]
            assert form["client_id"] == [CLIENT_ID]
            assert form["client_secret"] == ["canvas-secret"]
            assert "code_verifier" not in form
            body = {
                "access_token": "temporary-token",
                "refresh_token": "discard-me",
                "user": {"id": 42, "name": "Token Name"},
            }
        else:
            assert kwargs["headers"]["Authorization"] == "Bearer temporary-token"  # type: ignore[index]
            body = {
                "id": 42,
                "login_id": "  learner42  ",
                "primary_email": " learner42@example.edu ",
                "name": " Profile Name ",
            }
        return GuardedResponse(200, json.dumps(body).encode(), {})

    monkeypatch.setattr("engage.identity.adapters.canvas.guarded_request", guarded_request)
    adapter = CanvasOAuthAdapter(dynamic_provider)
    assert adapter._use_guard is True
    profile = adapter.exchange("auth-code", "", REDIRECT)

    assert profile.external_user_id == "42"
    assert profile.username == "learner42"
    assert profile.email == "learner42@example.edu"
    assert profile.name == "Profile Name"
    assert [call[0] for call in requests] == ["POST", "GET"]
    assert requests[0][1] == f"{BASE}/login/oauth2/token"
    assert requests[1][1] == f"{BASE}/api/v1/users/self/profile"
    assert all(call[2]["max_bytes"] == 256 * 1024 for call in requests)
    assert all(call[2]["allow_private"] is False for call in requests)


def test_canvas_internal_base_url_bypasses_guard(
    dynamic_provider: LoginProvider, settings: Any
) -> None:
    """Explicit internal_base_url bypasses guarded_request even for pushed/dynamic providers."""
    settings.DEBUG = False
    settings.ENGAGE_SECRETS_KEYS = [generate_key()]
    dynamic_provider.internal_base_url = "http://canvas.internal"
    dynamic_provider.client_secret_encrypted = encrypt("encrypted-secret")
    dynamic_provider.save(update_fields=["internal_base_url", "client_secret_encrypted"])

    adapter = CanvasOAuthAdapter(dynamic_provider)
    assert adapter._use_guard is False

    token_body = json.dumps({"user": {"id": 42}, "access_token": "temporary-token"}).encode()
    profile_body = json.dumps({"id": 42, "login_id": "learner42"}).encode()

    def fake_requests_request(_method: str, url: str, **_kwargs: Any) -> MagicMock:
        resp = MagicMock()
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        resp.status_code = 200
        if url.endswith("/login/oauth2/token"):
            resp.iter_content.return_value = [token_body]
        elif url.endswith("/api/v1/users/self/profile"):
            resp.iter_content.return_value = [profile_body]
        else:
            raise AssertionError(f"Unexpected URL: {url}")
        return resp

    with (
        patch("engage.identity.adapters.canvas.guarded_request") as mock_guard,
        patch(
            "engage.identity.adapters.canvas.requests.request",
            side_effect=fake_requests_request,
        ) as mock_req,
    ):
        profile = adapter.exchange("auth-code", "", REDIRECT)

    assert profile.external_user_id == "42"
    assert mock_guard.call_count == 0
    assert [call.args[1] for call in mock_req.call_args_list] == [
        "http://canvas.internal/login/oauth2/token",
        "http://canvas.internal/api/v1/users/self/profile",
    ]


@pytest.mark.parametrize("profile_status", [401, 503])
def test_canvas_profile_failure_falls_back_to_token_user(
    dynamic_provider: LoginProvider,
    monkeypatch: pytest.MonkeyPatch,
    profile_status: int,
) -> None:
    """A failed profile lookup cannot block sign-in or replace the token ID."""

    def guarded_request(method: str, _url: str, **_kwargs: object) -> GuardedResponse:
        if method == "POST":
            return GuardedResponse(
                200,
                json.dumps(
                    {"access_token": "temporary-token", "user": {"id": 42, "name": "Canvas"}}
                ).encode(),
                {},
            )
        return GuardedResponse(profile_status, b"", {})

    monkeypatch.setattr("engage.identity.adapters.canvas.guarded_request", guarded_request)
    profile = CanvasOAuthAdapter(dynamic_provider).exchange("auth-code", "", REDIRECT)

    assert profile.external_user_id == "42"
    assert profile.name == "Canvas"
    assert profile.username == ""
    assert profile.email is None


def test_canvas_profile_id_conflict_and_missing_id_fail_closed(
    dynamic_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-empty profile responses must match the token user ID and cannot omit id."""
    for bad_profile in [{"id": 43, "name": "Different user"}, {"login_id": "someone_else"}]:
        bodies = [
            {"user": {"id": 42}, "access_token": "temporary-token"},
            bad_profile,
        ]

        def guarded_request(
            _method: str, _url: str, *, _bodies: list[dict[str, Any]] = bodies, **_kwargs: object
        ) -> GuardedResponse:
            return GuardedResponse(200, json.dumps(_bodies.pop(0)).encode(), {})

        monkeypatch.setattr("engage.identity.adapters.canvas.guarded_request", guarded_request)
        with pytest.raises(CanvasOAuthError):
            CanvasOAuthAdapter(dynamic_provider).exchange("auth-code", "", REDIRECT)


def test_canvas_profile_value_rejects_control_characters(
    provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control characters in profile fields are discarded while valid values are trimmed."""
    bodies = [
        {"user": {"id": 42, "name": "Fallback\nName"}, "access_token": "temporary-token"},
        {
            "id": 42,
            "login_id": "bad\x00login",
            "primary_email": "bad\r@example.edu",
            "name": "  Valid Name  ",
        },
    ]

    def fake_http(_method: str, _url: str, **_kwargs: object) -> tuple[int, bytes]:
        return 200, json.dumps(bodies.pop(0)).encode()

    monkeypatch.setattr("engage.identity.adapters.canvas._http", fake_http)
    profile = CanvasOAuthAdapter(provider).exchange("auth-code", "", REDIRECT)

    assert profile.username == ""
    assert profile.email is None
    assert profile.name == "Valid Name"


def test_canvas_profile_guard_failure_falls_back_to_token_user(
    dynamic_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guarded profile transport failure is optional enrichment, not an auth failure."""

    def guarded_request(method: str, _url: str, **_kwargs: object) -> GuardedResponse:
        if method == "GET":
            raise GuardError("transport")
        return GuardedResponse(
            200,
            json.dumps({"user": {"id": 42, "name": "Canvas"}, "access_token": "token"}).encode(),
            {},
        )

    monkeypatch.setattr("engage.identity.adapters.canvas.guarded_request", guarded_request)
    profile = CanvasOAuthAdapter(dynamic_provider).exchange("auth-code", "", REDIRECT)

    assert profile.external_user_id == "42"
    assert profile.name == "Canvas"


def test_canvas_token_response_must_include_an_immutable_user_id(
    dynamic_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Malformed and overlong token user IDs are rejected without truncation."""

    def guarded_request(_method: str, _url: str, **_kwargs: object) -> GuardedResponse:
        return GuardedResponse(200, json.dumps({"user": {"id": "x" * 256}}).encode(), {})

    monkeypatch.setattr("engage.identity.adapters.canvas.guarded_request", guarded_request)
    with pytest.raises(CanvasOAuthError, match="valid user ID"):
        CanvasOAuthAdapter(dynamic_provider).exchange("auth-code", "", REDIRECT)


@pytest.mark.django_db
@pytest.mark.parametrize("target_ip", ["169.254.169.254", "127.0.0.1"])
def test_canvas_guarded_ssrf_refusal_and_debug_allow_private_hosts(
    monkeypatch: pytest.MonkeyPatch, settings: Any, target_ip: str
) -> None:
    """DEBUG + ENGAGE_DR_ALLOW_PRIVATE_HOSTS admits private hosts, but never a link-local one."""
    monkeypatch.setenv("CANVAS_SSRF_SECRET", "ssrf-secret")
    base = f"https://{target_ip}"
    lp = LoginProvider.objects.create(
        kind="canvas",
        name=f"Canvas SSRF {target_ip}",
        base_url=base,
        client_id="ssrf-client",
        client_secret_env="CANVAS_SSRF_SECRET",
    )
    LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id=f"lti-ssrf-{target_ip}",
        auth_login_url=f"{base}/api/lti/authorize_redirect",
        auth_token_url=f"{base}/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        login_provider=lp,
        source=LTIRegistration.Source.DYNAMIC,
    )
    adapter = CanvasOAuthAdapter(lp)
    assert adapter._use_guard is True

    settings.DEBUG = False
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = False
    with patch("engage.http_guard._connection_pool") as mock_pool:
        with pytest.raises(CanvasOAuthError, match="host_refused"):
            adapter.exchange("code", "", REDIRECT)
        assert mock_pool.call_count == 0

    settings.DEBUG = True
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = True
    seen_pools: list[tuple[str, int, str]] = []

    def fail_pool(target: Any, address: str, _timeout: Any, _deadline: Any) -> Any:
        seen_pools.append((target.host, target.port, address))
        pool = MagicMock()
        pool.urlopen.side_effect = OSError("connection blocked in test")
        return pool

    link_local = target_ip.startswith("169.254.")
    with patch("engage.http_guard._connection_pool", side_effect=fail_pool):
        with pytest.raises(CanvasOAuthError, match="host_refused" if link_local else "transport"):
            adapter.exchange("code", "", REDIRECT)
    assert seen_pools == ([] if link_local else [(target_ip, 443, target_ip)])


def test_canvas_login_initiation_stores_no_pkce_verifier(
    client: Client, provider: LoginProvider
) -> None:
    """The regular login view stores a blank verifier and omits a PKCE challenge."""
    response = client.get(reverse("identity:login", kwargs={"provider_id": provider.pk}))

    assert response.status_code == 302
    assert "code_challenge" not in parse_qs(urlsplit(response["Location"]).query)
    assert OAuthAttempt.objects.get(provider=provider).code_verifier == ""


def test_lti_continue_stores_no_pkce_verifier_for_canvas(
    client: Client, provider: LoginProvider
) -> None:
    """LTI-launched Canvas login uses the same no-PKCE adapter seam."""
    registration = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="lti-canvas-client",
        auth_login_url="https://school.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://school.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        login_provider=provider,
    )
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="1")
    context = LTIContext.objects.create(deployment=deployment, context_id="opaque-context")
    token = "canvas-lti-token"
    correlation = "canvas-lti-correlation"
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest(correlation),
        registration=registration,
        deployment=deployment,
        context=context,
        subject="canvas-lti-subject",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client.cookies[CORRELATION_COOKIE] = append_correlation_binding("", correlation)

    response = client.get(f"/lti/continue/{token}/")

    assert response.status_code == 302
    assert "code_challenge" not in parse_qs(urlsplit(response["Location"]).query)
    assert OAuthAttempt.objects.get(provider=provider).code_verifier == ""


def test_canvas_callback_end_to_end_adopts_lti_identity_without_persisting_tokens(
    client: Client, provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Full lti:continue -> identity:callback adopts orphan LTIIdentity without saving tokens."""
    registration = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="lti-canvas-adopt",
        auth_login_url=f"{BASE}/api/lti/authorize_redirect",
        auth_token_url=f"{BASE}/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        login_provider=provider,
    )
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="dep-adopt")
    context = LTIContext.objects.create(deployment=deployment, context_id="opaque-adopt")
    org = Organization.objects.create(
        name="Canvas Org", slug="canvas-org", kind=Organization.Kind.COURSE_SPACE
    )
    orphan_user = User.objects.create_user(email=None, display_name="Orphan LTI")
    lti_identity = LTIIdentity.objects.create(
        registration=registration,
        subject="lti-sub-999",
        user=orphan_user,
    )
    Membership.objects.create(organization=org, user=orphan_user, role=Membership.Role.MEMBER)

    token = "canvas-adopt-token"
    correlation = "canvas-adopt-correlation"
    pending = PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest(correlation),
        registration=registration,
        deployment=deployment,
        context=context,
        subject="lti-sub-999",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client.cookies[CORRELATION_COOKIE] = append_correlation_binding("", correlation)

    continue_resp = client.get(f"/lti/continue/{token}/")
    assert continue_resp.status_code == 302
    state = parse_qs(urlsplit(continue_resp["Location"]).query)["state"][0]

    access_token = "secret-canvas-access-token"
    refresh_token = "secret-canvas-refresh-token"

    def fake_requests_request(method: str, url: str, **_kwargs: Any) -> MagicMock:
        resp = MagicMock()
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        resp.status_code = 200
        if method == "POST" and url.endswith("/login/oauth2/token"):
            payload = {
                "access_token": access_token,
                "refresh_token": refresh_token,
                "user": {"id": 42, "name": "Canvas Learner"},
            }
        elif method == "GET" and url.endswith("/api/v1/users/self/profile"):
            payload = {
                "id": 42,
                "login_id": "learner42",
                "primary_email": "learner42@example.edu",
                "name": "Canvas Learner",
            }
        else:
            raise AssertionError(f"Unexpected request: {method} {url}")
        resp.iter_content.return_value = [json.dumps(payload).encode()]
        return resp

    monkeypatch.setattr("engage.identity.adapters.canvas.requests.request", fake_requests_request)

    callback_resp = client.get(
        reverse("identity:callback", kwargs={"provider_id": provider.pk}),
        {"state": state, "code": "canvas-auth-code"},
    )
    assert callback_resp.status_code == 302
    assert callback_resp["Location"] == reverse("identity:confirm_link")
    prompt_resp = client.get(callback_resp["Location"])
    assert prompt_resp.status_code == 200
    import re

    tok = re.search(rb'name="token"\s+value="([^"]+)"', prompt_resp.content)
    assert tok is not None
    confirm_resp = client.post(
        reverse("identity:confirm_link"),
        {"token": tok.group(1).decode("ascii"), "decision": "confirm"},
    )
    assert confirm_resp.status_code == 302

    account = ProviderAccount.objects.get(provider=provider, external_user_id="42")
    oauth_user = account.user
    assert oauth_user.pk != orphan_user.pk
    orphan_user.refresh_from_db()
    lti_identity.refresh_from_db()
    pending.refresh_from_db()
    attempt = OAuthAttempt.objects.get(provider=provider)
    assert orphan_user.is_active is False
    assert lti_identity.user == oauth_user
    assert Membership.objects.get(organization=org, user=oauth_user).role == Membership.Role.MEMBER
    assert pending.consumed_at is not None
    assert attempt.consumed_at is not None
    assert LaunchGrant.objects.filter(user=oauth_user, context=context).exists()

    persisted_blob = json.dumps(
        {
            "attempt": [attempt.code_verifier, attempt.next_path, attempt.state_hash],
            "account": [account.external_user_id, account.username],
            "session": dict(client.session),
        }
    )
    assert access_token not in persisted_blob
    assert refresh_token not in persisted_blob


@pytest.mark.django_db
def test_canvas_launch_subject_verification_match_mismatch_and_absent_confirmation(
    client: Client,
    provider: LoginProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Canvas checks OAuth user ID against lms_user_id and prompts when lms_user_id is absent."""
    import re

    registration = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="lti-canvas-subject-check",
        auth_login_url=f"{BASE}/api/lti/authorize_redirect",
        auth_token_url=f"{BASE}/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        platform_family="canvas",
        login_provider=provider,
    )
    deployment = LTIDeployment.objects.create(registration=registration, deployment_id="dep-sub")
    context = LTIContext.objects.create(
        deployment=deployment, context_id="ctx-sub", lms_course_id="101"
    )

    def stub_canvas(user_id: int) -> Any:
        def fake_req(method: str, url: str, **_kwargs: Any) -> MagicMock:
            resp = MagicMock()
            resp.__enter__.return_value = resp
            resp.__exit__.return_value = False
            resp.status_code = 200
            payload = (
                {"access_token": "tok", "user": {"id": user_id, "name": f"User {user_id}"}}
                if method == "POST"
                else {"id": user_id, "login_id": f"u{user_id}", "name": f"User {user_id}"}
            )
            resp.iter_content.return_value = [json.dumps(payload).encode()]
            return resp

        return fake_req

    def launch_and_callback(token: str, subject: str, lms_user_id: str, oauth_uid: int) -> Any:
        corr = f"corr-{token}"
        PendingLaunch.objects.create(
            token_hash=_digest(token),
            correlation_hash=_digest(corr),
            registration=registration,
            deployment=deployment,
            context=context,
            subject=subject,
            lms_user_id=lms_user_id,
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        client.cookies[CORRELATION_COOKIE] = append_correlation_binding("", corr)
        cont = client.get(f"/lti/continue/{token}/")
        assert cont.status_code == 302
        state = parse_qs(urlsplit(cont["Location"]).query)["state"][0]
        with patch(
            "engage.identity.adapters.canvas.requests.request",
            stub_canvas(oauth_uid),
        ):
            return client.get(
                reverse("identity:callback", kwargs={"provider_id": provider.pk}),
                {"state": state, "code": "code"},
            )

    # 1. Mismatch (attacker launches with spoofed/other lms_user_id != OAuth user 42) -> 409.
    mismatch_res = launch_and_callback("tok-mismatch", "lti-sub-1", "999", 42)
    assert mismatch_res.status_code == 409
    assert not LTIIdentity.objects.filter(registration=registration, subject="lti-sub-1").exists()
    assert "_auth_user_id" not in client.session

    # 2. Match (lms_user_id == OAuth user 42) -> silent 302 login & LTIIdentity bound.
    match_res = launch_and_callback("tok-match", "lti-sub-match", "42", 42)
    assert match_res.status_code == 302
    assert LTIIdentity.objects.filter(registration=registration, subject="lti-sub-match").exists()

    # 3. Absent canvas_user_id (lms_user_id == "") -> confirmation screen, then silent on repeat.
    fresh_client = Client()
    confirm_redir = launch_and_callback_with(
        fresh_client,
        provider,
        registration,
        deployment,
        context,
        "tok-confirm",
        "lti-sub-noconf",
        "",
        77,
        stub_canvas,
    )
    assert confirm_redir.status_code == 302
    assert confirm_redir["Location"] == reverse("identity:confirm_link")
    confirm_page = fresh_client.get(confirm_redir["Location"])
    assert confirm_page.status_code == 200
    assert b"Continue and link account" in confirm_page.content
    assert "_auth_user_id" not in fresh_client.session
    assert not LTIIdentity.objects.filter(
        registration=registration, subject="lti-sub-noconf"
    ).exists()

    match = re.search(rb'name="token"\s+value="([^"]+)"', confirm_page.content)
    assert match is not None
    done = fresh_client.post(
        reverse("identity:confirm_link"),
        {"token": match.group(1).decode("ascii"), "decision": "confirm"},
    )
    assert done.status_code == 302
    assert LTIIdentity.objects.filter(registration=registration, subject="lti-sub-noconf").exists()

    # Repeat launch for the same bound subject skips confirmation silently in a fresh browser.
    repeat_client = Client()
    repeat_res = launch_and_callback_with(
        repeat_client,
        provider,
        registration,
        deployment,
        context,
        "tok-repeat",
        "lti-sub-noconf",
        "",
        77,
        stub_canvas,
    )
    assert repeat_res.status_code == 302


def launch_and_callback_with(
    client: Client,
    provider: LoginProvider,
    registration: LTIRegistration,
    deployment: LTIDeployment,
    context: LTIContext,
    token: str,
    subject: str,
    lms_user_id: str,
    oauth_uid: int,
    stub_canvas: Any,
) -> Any:
    corr = f"corr-{token}"
    PendingLaunch.objects.create(
        token_hash=_digest(token),
        correlation_hash=_digest(corr),
        registration=registration,
        deployment=deployment,
        context=context,
        subject=subject,
        lms_user_id=lms_user_id,
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client.cookies[CORRELATION_COOKIE] = append_correlation_binding("", corr)
    cont = client.get(f"/lti/continue/{token}/")
    assert cont.status_code == 302
    state = parse_qs(urlsplit(cont["Location"]).query)["state"][0]
    with patch("engage.identity.adapters.canvas.requests.request", stub_canvas(oauth_uid)):
        return client.get(
            reverse("identity:callback", kwargs={"provider_id": provider.pk}),
            {"state": state, "code": "code"},
        )
