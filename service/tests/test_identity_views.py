"""Integration and security tests for engage.identity HTTP views."""

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from engage.identity.adapters.base import Profile
from engage.identity.adapters.openedx import OpenEdxOAuthAdapter, OpenEdxOAuthError
from engage.identity.flows import PENDING_LTI_LINK_SESSION_KEY
from engage.identity.models import LoginProvider, OAuthAttempt
from engage.lti.models import (
    LaunchGrant,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    PendingLaunch,
)

User = get_user_model()


@pytest.fixture
def login_provider(db: None) -> LoginProvider:
    """Provide an enabled Open edX login provider."""
    return LoginProvider.objects.create(
        kind="openedx",
        name="Open edX Campus",
        base_url="https://lms.example.edu",
        client_id="engage-client-id",
        client_secret_env="TEST_SECRET_ENV",
        enabled=True,
    )


@pytest.fixture
def disabled_provider(db: None) -> LoginProvider:
    """Provide a disabled login provider."""
    return LoginProvider.objects.create(
        kind="openedx",
        name="Disabled Campus",
        base_url="https://disabled.example.edu",
        client_id="disabled-client-id",
        client_secret_env="TEST_SECRET_ENV",
        enabled=False,
    )


@pytest.fixture
def lti_registration(db: None, login_provider: LoginProvider) -> LTIRegistration:
    """Provide an LTI registration linked to the login provider."""
    return LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-client-id",
        auth_login_url="https://lms.example.edu/login/",
        auth_token_url="https://lms.example.edu/token/",
        platform_jwks_url="https://lms.example.edu/jwks.json",
        login_provider=login_provider,
    )


@pytest.fixture
def pending_launch(db: None, lti_registration: LTIRegistration) -> PendingLaunch:
    """Provide a sample pending launch."""
    deployment = LTIDeployment.objects.create(
        registration=lti_registration,
        deployment_id="1",
    )
    now = datetime.now(tz=UTC)
    return PendingLaunch.objects.create(
        token_hash="tok123" * 10,
        correlation_hash="corr123" * 8,
        registration=lti_registration,
        deployment=deployment,
        subject="sub-learner-99",
        resource_link_id="rl-99",
        recognized_roles=["Learner"],
        display_name="Learner Ninety-Nine",
        expires_at=now + timedelta(minutes=5),
    )


@pytest.mark.django_db
def test_providers_list_view(
    client: Client, login_provider: LoginProvider, disabled_provider: LoginProvider
) -> None:
    """Verify GET /auth/providers/ returns enabled providers and excludes disabled ones."""
    res = client.get(reverse("identity:providers"))
    assert res.status_code == 200
    data = res.json()
    assert len(data) == 1
    assert data[0]["id"] == str(login_provider.id)
    assert data[0]["name"] == login_provider.name
    assert data[0]["kind"] == "openedx"


@pytest.mark.django_db
def test_login_initiate_view_flow(client: Client, login_provider: LoginProvider) -> None:
    """Verify login initiation sets up OAuthAttempt with PKCE and redirects to provider."""
    login_url = reverse("identity:login", kwargs={"provider_id": login_provider.id})
    res = client.get(f"{login_url}?next=/clubs/robotics/")

    assert res.status_code == 302
    assert res.has_header("X-Frame-Options")
    assert res["X-Frame-Options"] == "DENY"

    redirect_location = res["Location"]
    assert "https://lms.example.edu/oauth2/authorize" in redirect_location
    assert "response_type=code" in redirect_location
    assert "code_challenge=" in redirect_location
    assert "code_challenge_method=S256" in redirect_location

    # Verify stored OAuthAttempt
    attempt = OAuthAttempt.objects.get(provider=login_provider)
    assert attempt.next_path == "/clubs/robotics/"
    assert not attempt.is_consumed
    assert attempt.is_valid
    assert len(attempt.code_verifier) > 30

    session_key = client.session.session_key
    assert session_key is not None
    expected_binding = hashlib.sha256(session_key.encode()).hexdigest()
    assert attempt.session_binding == expected_binding


@pytest.mark.django_db
@pytest.mark.parametrize(
    "attack_payload",
    [
        "https://attacker.com/steal",
        "http://attacker.com",
        "//attacker.com",
        "//attacker.com/path",
        r"/\attacker.com",
        r"/\\attacker.com",
        r"\attacker.com",
        "javascript:alert(1)",
        "data:text/html,evil",
    ],
)
def test_login_initiate_sanitizes_open_redirect(
    client: Client, login_provider: LoginProvider, attack_payload: str
) -> None:
    """Verify open redirect URLs in next parameter are sanitized to /."""
    login_url = reverse("identity:login", kwargs={"provider_id": login_provider.id})
    client.get(f"{login_url}?next={attack_payload}")
    attempt = OAuthAttempt.objects.filter(provider=login_provider).first()
    assert attempt is not None
    assert attempt.next_path == "/"
    attempt.delete()


@pytest.mark.django_db
def test_login_initiate_disabled_or_missing_provider(
    client: Client, disabled_provider: LoginProvider
) -> None:
    """Verify requesting login for disabled or non-existent provider returns 404."""
    disabled_url = reverse("identity:login", kwargs={"provider_id": disabled_provider.id})
    res = client.get(disabled_url)
    assert res.status_code == 404
    assert res["X-Frame-Options"] == "DENY"

    # With JSON accept
    res_json = client.get(disabled_url, HTTP_ACCEPT="application/json")
    assert res_json.status_code == 404
    assert res_json.json()["error"] == "provider_disabled"


@pytest.mark.django_db
def test_callback_view_success(client: Client, login_provider: LoginProvider) -> None:
    """Verify valid callback completes login, creates user, and redirects to next_path."""
    # 1. Initiate login
    login_url = reverse("identity:login", kwargs={"provider_id": login_provider.id})
    client.get(f"{login_url}?next=/my/dashboard/")

    attempt = OAuthAttempt.objects.get(provider=login_provider)

    # Update state_hash with known test state to verify callback exchange
    state_param = "test_state_123"
    attempt.state_hash = hashlib.sha256(state_param.encode()).hexdigest()
    attempt.save(update_fields=["state_hash"])

    callback_url = reverse("identity:callback", kwargs={"provider_id": login_provider.id})
    mock_profile = Profile(
        external_user_id="edx-user-77",
        username="learner77",
        email="learner77@example.edu",
        name="Learner 77",
    )

    with patch.object(OpenEdxOAuthAdapter, "exchange", return_value=mock_profile):
        res = client.get(f"{callback_url}?code=valid_auth_code&state={state_param}")

    assert res.status_code == 302
    assert res["Location"] == "/my/dashboard/"

    # Verify user is logged in
    assert "_auth_user_id" in client.session
    user = User.objects.get(email="learner77@example.edu")
    assert client.session["_auth_user_id"] == str(user.id)

    # Verify attempt is consumed
    attempt.refresh_from_db()
    assert attempt.is_consumed


@pytest.mark.django_db
def test_callback_view_replayed_state_rejected(
    client: Client, login_provider: LoginProvider
) -> None:
    """Verify that replaying a consumed state returns 400 state_invalid."""
    state_param = "test_state_replay"
    now = datetime.now(tz=UTC)
    OAuthAttempt.objects.create(
        provider=login_provider,
        state_hash=hashlib.sha256(state_param.encode()).hexdigest(),
        code_verifier="verifier",
        session_binding="dummy_binding",
        expires_at=now + timedelta(minutes=5),
        consumed_at=now,  # ALREADY CONSUMED!
    )

    callback_url = reverse("identity:callback", kwargs={"provider_id": login_provider.id})
    res = client.get(
        f"{callback_url}?code=some_code&state={state_param}",
        HTTP_ACCEPT="application/json",
    )
    assert res.status_code == 400
    assert res.json()["error"] == "state_invalid"


@pytest.mark.django_db
def test_callback_view_session_binding_mismatch_rejected(
    client: Client, login_provider: LoginProvider
) -> None:
    """Verify state from a different browser session is rejected."""
    state_param = "session_binding_test"
    now = datetime.now(tz=UTC)
    OAuthAttempt.objects.create(
        provider=login_provider,
        state_hash=hashlib.sha256(state_param.encode()).hexdigest(),
        code_verifier="verifier",
        session_binding="attacker_session_hash",
        expires_at=now + timedelta(minutes=5),
    )

    callback_url = reverse("identity:callback", kwargs={"provider_id": login_provider.id})
    res = client.get(
        f"{callback_url}?code=some_code&state={state_param}",
        HTTP_ACCEPT="application/json",
    )
    assert res.status_code == 400
    assert res.json()["error"] == "state_invalid"


@pytest.mark.django_db
def test_callback_view_provider_error(client: Client, login_provider: LoginProvider) -> None:
    """Verify provider error parameters are rendered as provider_error securely."""
    callback_url = reverse("identity:callback", kwargs={"provider_id": login_provider.id})
    res = client.get(
        f"{callback_url}?error=access_denied&error_description=User+declined",
        HTTP_ACCEPT="application/json",
    )
    assert res.status_code == 400
    data = res.json()
    assert data["error"] == "provider_error"
    assert "refused or cancelled" in data["detail"]
    assert "User declined" not in data["detail"]


@pytest.mark.django_db
def test_callback_view_with_pending_launch_attaches_identity(
    client: Client, login_provider: LoginProvider, pending_launch: PendingLaunch
) -> None:
    """Verify completing OAuth callback with a linked pending launch attaches LTI identity."""
    # The launch carried the username, so the binding is verified rather than confirmed.
    pending_launch.lms_user_id = "learner99"
    pending_launch.save(update_fields=["lms_user_id"])
    client.get(reverse("identity:login", kwargs={"provider_id": login_provider.id}))
    session_key = client.session.session_key
    assert session_key is not None

    state_param = "launch_linked_state"
    now = datetime.now(tz=UTC)
    OAuthAttempt.objects.create(
        provider=login_provider,
        state_hash=hashlib.sha256(state_param.encode()).hexdigest(),
        code_verifier="verifier_123",
        session_binding=hashlib.sha256(session_key.encode()).hexdigest(),
        pending_launch=pending_launch,
        next_path="/c/some-context/",
        expires_at=now + timedelta(minutes=5),
    )

    callback_url = reverse("identity:callback", kwargs={"provider_id": login_provider.id})
    mock_profile = Profile(
        external_user_id="edx-user-99",
        username="learner99",
        email="learner99@example.edu",
        name="Learner Ninety-Nine",
    )

    with patch.object(OpenEdxOAuthAdapter, "exchange", return_value=mock_profile):
        res = client.get(f"{callback_url}?code=auth_code&state={state_param}")

    assert res.status_code == 302
    assert res["Location"] == "/c/some-context/"

    user = User.objects.get(email="learner99@example.edu")
    identity = LTIIdentity.objects.get(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
    )
    assert identity.user == user

    # Verify pending launch is marked consumed
    pending_launch.refresh_from_db()
    assert pending_launch.is_consumed

    # Verify session-bound LaunchGrant was issued
    grant = LaunchGrant.objects.filter(user=user).first()
    assert grant is not None


@pytest.mark.django_db
def test_logout_view(client: Client, login_provider: LoginProvider) -> None:
    """Verify POST /auth/logout/ clears session and revokes session LaunchGrants."""
    user = User.objects.create_user(email="user@example.edu")
    client.force_login(user)

    # Create active LaunchGrant tied to this session
    session_key = client.session.session_key
    assert session_key is not None
    digest = hashlib.sha256(session_key.encode()).hexdigest()

    now = datetime.now(tz=UTC)
    grant = LaunchGrant.objects.create(
        user=user,
        session_key=digest,
        registration=login_provider.lti_registrations.first()
        or LTIRegistration.objects.create(
            issuer="https://issuer.example.edu",
            client_id="client-id",
            login_provider=login_provider,
        ),
        deployment=LTIDeployment.objects.create(
            registration=login_provider.lti_registrations.first(),
            deployment_id="1",
        ),
        resource_link_id="rl-1",
        expires_at=now + timedelta(hours=1),
    )

    logout_url = reverse("identity:logout")
    res = client.post(logout_url, HTTP_ACCEPT="application/json")
    assert res.status_code == 200
    assert res.json()["detail"] == "Successfully logged out."

    # User logged out
    assert "_auth_user_id" not in client.session

    # LaunchGrant revoked
    grant.refresh_from_db()
    assert grant.is_revoked


@pytest.mark.django_db
def test_logout_view_methods_and_csrf(login_provider: LoginProvider) -> None:
    """Verify GET on logout returns 405 and POST enforces CSRF."""
    logout_url = reverse("identity:logout")

    # GET is rejected
    client = Client()
    get_res = client.get(logout_url)
    assert get_res.status_code == 405

    # POST without CSRF token when checks enforced is rejected
    csrf_client = Client(enforce_csrf_checks=True)
    post_res = csrf_client.post(logout_url)
    assert post_res.status_code == 403


@pytest.mark.django_db
def test_callback_view_provider_error_sanitization(
    client: Client, login_provider: LoginProvider
) -> None:
    """Verify error parameters from provider are logged but not reflected verbatim."""
    callback_url = reverse("identity:callback", kwargs={"provider_id": login_provider.id})
    phishing_text = "Session locked. Verify at evil-phishing.com"
    res = client.get(
        f"{callback_url}?error=access_denied&error_description={phishing_text}",
        HTTP_ACCEPT="application/json",
    )
    assert res.status_code == 400
    assert res.json()["error"] == "provider_error"
    # Ensure attacker phishing text is never reflected back in response
    assert phishing_text not in res.content.decode()


@pytest.mark.django_db
def test_callback_view_expired_pending_launch_rejected(
    client: Client,
    login_provider: LoginProvider,
    pending_launch: PendingLaunch,
) -> None:
    """Verify callback rejects expired or consumed PendingLaunch."""
    # Mark pending launch as expired
    pending_launch.expires_at = datetime.now(tz=UTC) - timedelta(minutes=1)
    pending_launch.save(update_fields=["expires_at"])

    # Initiate login
    login_url = reverse("identity:login", kwargs={"provider_id": login_provider.id})
    client.get(login_url)

    attempt = OAuthAttempt.objects.get(provider=login_provider)
    attempt.pending_launch = pending_launch
    state_param = "test_expired_launch"
    attempt.state_hash = hashlib.sha256(state_param.encode()).hexdigest()
    attempt.save(update_fields=["pending_launch", "state_hash"])

    callback_url = reverse("identity:callback", kwargs={"provider_id": login_provider.id})
    res = client.get(
        f"{callback_url}?code=some_code&state={state_param}",
        HTTP_ACCEPT="application/json",
    )
    assert res.status_code == 400
    assert res.json()["error"] == "state_invalid"


@pytest.mark.django_db
def test_callback_view_oauth_exchange_error(client: Client, login_provider: LoginProvider) -> None:
    """Verify callback handles adapter exchange errors gracefully with 400."""
    login_url = reverse("identity:login", kwargs={"provider_id": login_provider.id})
    client.get(login_url)

    attempt = OAuthAttempt.objects.get(provider=login_provider)
    state_param = "test_exchange_err"
    attempt.state_hash = hashlib.sha256(state_param.encode()).hexdigest()
    attempt.save(update_fields=["state_hash"])

    callback_url = reverse("identity:callback", kwargs={"provider_id": login_provider.id})
    exchange_error = OpenEdxOAuthError("Token invalid")
    with patch.object(OpenEdxOAuthAdapter, "exchange", side_effect=exchange_error):
        res = client.get(
            f"{callback_url}?code=bad_code&state={state_param}",
            HTTP_ACCEPT="application/json",
        )

    assert res.status_code == 400
    assert res.json()["error"] == "provider_error"


@pytest.mark.django_db
def test_providers_view_headers_and_disabled(
    client: Client, login_provider: LoginProvider, disabled_provider: LoginProvider
) -> None:
    """Verify providers endpoint sets X-Frame-Options: DENY and excludes disabled providers."""
    res = client.get(reverse("identity:providers"))
    assert res.status_code == 200
    assert res.has_header("X-Frame-Options")
    assert res["X-Frame-Options"] == "DENY"
    data = res.json()
    assert len(data) == 1
    assert data[0]["id"] == str(login_provider.id)


@pytest.mark.django_db
def test_openedx_launch_subject_verification_match_mismatch_and_absent(
    client: Client,
    login_provider: LoginProvider,
    lti_registration: LTIRegistration,
) -> None:
    """Open edX verifies lms_user_id case-insensitively and asks for confirmation when absent."""
    deployment = LTIDeployment.objects.create(
        registration=lti_registration, deployment_id="dep-edx"
    )

    def run_callback(state: str, lms_user_id: str, subject: str, profile: Profile) -> Any:
        pending = PendingLaunch.objects.create(
            token_hash=hashlib.sha256(f"tok-{state}".encode()).hexdigest(),
            correlation_hash=hashlib.sha256(f"corr-{state}".encode()).hexdigest(),
            registration=lti_registration,
            deployment=deployment,
            subject=subject,
            lms_user_id=lms_user_id,
            resource_link_id="rl-1",
            expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
        )
        client.get(reverse("identity:login", kwargs={"provider_id": login_provider.id}))
        session_key = client.session.session_key or ""
        OAuthAttempt.objects.create(
            provider=login_provider,
            state_hash=hashlib.sha256(state.encode()).hexdigest(),
            code_verifier="verifier",
            session_binding=hashlib.sha256(session_key.encode()).hexdigest(),
            pending_launch=pending,
            next_path="/",
            expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
        )
        with patch.object(OpenEdxOAuthAdapter, "exchange", return_value=profile):
            return client.get(
                reverse("identity:callback", kwargs={"provider_id": login_provider.id}),
                {"code": "c", "state": state},
            )

    profile = Profile(
        external_user_id="42",
        username="Alice_EdX",
        email="alice@example.edu",
        name="Alice",
    )

    mismatch = run_callback("s-mismatch", "other_user", "edx-sub-1", profile)
    assert mismatch.status_code == 409
    assert not LTIIdentity.objects.filter(
        registration=lti_registration, subject="edx-sub-1"
    ).exists()

    matched = run_callback("s-match", "alice_edx", "edx-sub-2", profile)
    assert matched.status_code == 302
    assert LTIIdentity.objects.filter(registration=lti_registration, subject="edx-sub-2").exists()

    absent = run_callback("s-absent", "", "edx-sub-3", profile)
    assert absent.status_code == 302
    assert absent["Location"] == reverse("identity:confirm_link")
    assert not LTIIdentity.objects.filter(
        registration=lti_registration, subject="edx-sub-3"
    ).exists()


@pytest.mark.django_db
def test_openedx_first_binding_without_username_confirms_then_repeat_is_silent(
    login_provider: LoginProvider,
    lti_registration: LTIRegistration,
) -> None:
    """Open edX launches without a username need one confirmation, then bind and skip it."""
    import re

    deployment = LTIDeployment.objects.create(
        registration=lti_registration, deployment_id="dep-edx-confirm"
    )
    profile = Profile(
        external_user_id="77",
        username="carol_edx",
        email="carol@example.edu",
        name="Carol",
    )

    def launch(test_client: Client, state: str) -> Any:
        pending = PendingLaunch.objects.create(
            token_hash=hashlib.sha256(f"tok-{state}".encode()).hexdigest(),
            correlation_hash=hashlib.sha256(f"corr-{state}".encode()).hexdigest(),
            registration=lti_registration,
            deployment=deployment,
            subject="edx-sub-confirm",
            lms_user_id="",
            resource_link_id="rl-confirm",
            expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
        )
        test_client.get(reverse("identity:login", kwargs={"provider_id": login_provider.id}))
        session_key = test_client.session.session_key or ""
        OAuthAttempt.objects.create(
            provider=login_provider,
            state_hash=hashlib.sha256(state.encode()).hexdigest(),
            code_verifier="verifier",
            session_binding=hashlib.sha256(session_key.encode()).hexdigest(),
            pending_launch=pending,
            next_path="/",
            expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
        )
        with patch.object(OpenEdxOAuthAdapter, "exchange", return_value=profile):
            return test_client.get(
                reverse("identity:callback", kwargs={"provider_id": login_provider.id}),
                {"code": "c", "state": state},
            )

    first_client = Client()
    prompt_redirect = launch(first_client, "s-confirm-first")
    assert prompt_redirect.status_code == 302
    assert prompt_redirect["Location"] == reverse("identity:confirm_link")
    assert "_auth_user_id" not in first_client.session
    assert not LTIIdentity.objects.filter(
        registration=lti_registration, subject="edx-sub-confirm"
    ).exists()

    prompt = first_client.get(reverse("identity:confirm_link"))
    assert prompt.status_code == 200
    assert b"Continue and link account" in prompt.content
    token = re.search(rb'name="token"\s+value="([^"]+)"', prompt.content)
    assert token is not None

    confirmed = first_client.post(
        reverse("identity:confirm_link"),
        {"token": token.group(1).decode("ascii"), "decision": "confirm"},
    )
    assert confirmed.status_code == 302
    assert "_auth_user_id" in first_client.session
    assert LTIIdentity.objects.filter(
        registration=lti_registration, subject="edx-sub-confirm"
    ).exists()

    # A repeat launch for the bound identity goes straight through in a fresh browser.
    repeat_client = Client()
    repeat = launch(repeat_client, "s-confirm-repeat")
    assert repeat.status_code == 302
    assert repeat["Location"] != reverse("identity:confirm_link")
    assert PENDING_LTI_LINK_SESSION_KEY not in repeat_client.session
    assert "_auth_user_id" in repeat_client.session
    assert (
        LTIIdentity.objects.filter(registration=lti_registration, subject="edx-sub-confirm").count()
        == 1
    )


@pytest.mark.django_db
def test_oidc_first_binding_confirmation_confirm_repeat_cancel_and_token_security(
    client: Client,
) -> None:
    """First-time OIDC LTI linking requires confirmation; repeat is silent; cancel stays off."""
    import re

    from engage.identity.adapters.oidc import OidcIdentityAdapter
    from engage.lti.models import LTIContext

    oidc = LoginProvider.objects.create(
        kind="oidc",
        name="Campus OIDC",
        issuer="https://idp.example.edu",
        client_id="oidc-client",
        enabled=True,
    )
    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-oidc-conf",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
        login_provider=oidc,
        enabled=True,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    ctx = LTIContext.objects.create(deployment=dep, context_id="c1", title="Algorithms 101")

    def start_oidc_callback(test_client: Client, state: str, subject: str) -> Any:
        pending = PendingLaunch.objects.create(
            token_hash=hashlib.sha256(f"tok-{state}".encode()).hexdigest(),
            correlation_hash=hashlib.sha256(f"corr-{state}".encode()).hexdigest(),
            registration=reg,
            deployment=dep,
            context=ctx,
            subject=subject,
            resource_link_id="rl-1",
            expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
        )
        with patch.object(
            OidcIdentityAdapter, "authorize_url", return_value="https://idp.example.edu/auth"
        ):
            test_client.get(reverse("identity:login", kwargs={"provider_id": oidc.id}))
        attempt = OAuthAttempt.objects.filter(provider=oidc).order_by("-created_at").first()
        assert attempt is not None
        attempt.state_hash = hashlib.sha256(state.encode()).hexdigest()
        attempt.pending_launch = pending
        attempt.next_path = f"/c/{ctx.id}/"
        attempt.save(update_fields=["state_hash", "pending_launch", "next_path"])
        prof = Profile(
            external_user_id="sso-1",
            username="sso1",
            email="sso1@example.edu",
            name="SSO User",
        )
        with patch.object(OidcIdentityAdapter, "exchange", return_value=prof):
            return test_client.get(
                reverse("identity:callback", kwargs={"provider_id": oidc.id}),
                {"code": "code", "state": state},
            )

    # 1. Cancel flow: leaves user anonymous and creates no LTIIdentity.
    cancel_client = Client()
    prompt_redir1 = start_oidc_callback(cancel_client, "st-cancel", "sub-cancel")
    assert prompt_redir1.status_code == 302
    assert prompt_redir1["Location"] == reverse("identity:confirm_link")
    prompt1 = cancel_client.get(reverse("identity:confirm_link"))
    assert prompt1.status_code == 200
    assert "no-store" in prompt1["Cache-Control"]
    assert prompt1["X-Frame-Options"] == "DENY"
    assert prompt1["Referrer-Policy"] == "same-origin"
    assert b"Algorithms 101" in prompt1.content
    assert b"Campus OIDC" in prompt1.content
    assert "_auth_user_id" not in cancel_client.session
    tok1 = re.search(rb'name="token"\s+value="([^"]+)"', prompt1.content)
    assert tok1 is not None

    cancel_res = cancel_client.post(
        reverse("identity:confirm_link"),
        {"token": tok1.group(1).decode("ascii"), "decision": "cancel"},
    )
    assert cancel_res.status_code == 302
    assert cancel_res["Location"] == "/login"
    assert "_auth_user_id" not in cancel_client.session
    assert not LTIIdentity.objects.filter(registration=reg, subject="sub-cancel").exists()

    # Replaying canceled token fails with 400 state_invalid.
    replay_cancel = cancel_client.post(
        reverse("identity:confirm_link"),
        {"token": tok1.group(1).decode("ascii"), "decision": "confirm"},
        HTTP_ACCEPT="application/json",
    )
    assert replay_cancel.status_code == 400
    assert replay_cancel.json()["error"] == "state_invalid"

    # 2. Bad token consumes/rejects with 400 state_invalid, and CSRF check is enforced.
    bad_client = Client()
    prompt_bad_redir = start_oidc_callback(bad_client, "st-bad", "sub-bad")
    assert prompt_bad_redir.status_code == 302
    prompt_bad = bad_client.get(reverse("identity:confirm_link"))
    assert prompt_bad.status_code == 200
    bad_res = bad_client.post(
        reverse("identity:confirm_link"),
        {"token": "wrong-token", "decision": "confirm"},
        HTTP_ACCEPT="application/json",
    )
    assert bad_res.status_code == 400
    assert bad_res.json()["error"] == "state_invalid"
    assert not LTIIdentity.objects.filter(registration=reg, subject="sub-bad").exists()

    csrf_client = Client(enforce_csrf_checks=True)
    csrf_post = csrf_client.post(
        reverse("identity:confirm_link"), {"token": "x", "decision": "confirm"}
    )
    assert csrf_post.status_code == 403
    assert csrf_client.get(reverse("identity:confirm_link")).status_code == 400

    # 3. Confirm flow -> links LTIIdentity & logs in; repeat launch is silent.
    prompt_redir2 = start_oidc_callback(client, "st-confirm", "sub-confirm")
    assert prompt_redir2.status_code == 302
    prompt2 = client.get(reverse("identity:confirm_link"))
    assert prompt2.status_code == 200
    tok2 = re.search(rb'name="token"\s+value="([^"]+)"', prompt2.content)
    assert tok2 is not None
    token_str = tok2.group(1).decode("ascii")

    confirm_res = client.post(
        reverse("identity:confirm_link"),
        {"token": token_str, "decision": "confirm"},
    )
    assert confirm_res.status_code == 302
    assert confirm_res["Location"] == f"/c/{ctx.id}/"
    assert "_auth_user_id" in client.session
    assert LTIIdentity.objects.filter(registration=reg, subject="sub-confirm").exists()

    # Replaying confirm token returns 400 state_invalid.
    replay_confirm = client.post(
        reverse("identity:confirm_link"),
        {"token": token_str, "decision": "confirm"},
        HTTP_ACCEPT="application/json",
    )
    assert replay_confirm.status_code == 400
    assert replay_confirm.json()["error"] == "state_invalid"

    # Repeat launch for the same bound subject skips confirmation silently.
    repeat_res = start_oidc_callback(client, "st-repeat", "sub-confirm")
    assert repeat_res.status_code == 302
    assert repeat_res["Location"] == f"/c/{ctx.id}/"


@pytest.mark.django_db
def test_oidc_adoptable_orphan_lti_identity_requires_confirmation() -> None:
    """Adoptable orphan LTIIdentity prompts confirmation; non-orphan refuses with 409."""
    import re

    from engage.identity.adapters.oidc import OidcIdentityAdapter
    from engage.lti.models import LTIContext
    from engage.organizations.models import Membership, Organization

    oidc = LoginProvider.objects.create(
        kind="oidc",
        name="Campus OIDC",
        issuer="https://idp.example.edu",
        client_id="oidc-orphan-client",
        enabled=True,
    )
    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-oidc-orphan",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
        login_provider=oidc,
        enabled=True,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-orphan")
    ctx = LTIContext.objects.create(deployment=dep, context_id="c-orphan", title="Robotics 101")

    orphan_user = User.objects.create_user(email=None, display_name="Orphan Student")
    orphan_identity = LTIIdentity.objects.create(
        registration=reg,
        subject="sub-orphan",
        user=orphan_user,
    )
    club = Organization.objects.create(slug="robotics-club", name="Robotics Club")
    Membership.objects.create(organization=club, user=orphan_user, role="member")

    def start_callback(test_client: Client, state: str, subject: str) -> Any:
        pending = PendingLaunch.objects.create(
            token_hash=hashlib.sha256(f"tok-{state}".encode()).hexdigest(),
            correlation_hash=hashlib.sha256(f"corr-{state}".encode()).hexdigest(),
            registration=reg,
            deployment=dep,
            context=ctx,
            subject=subject,
            resource_link_id="rl-1",
            expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
        )
        with patch.object(
            OidcIdentityAdapter, "authorize_url", return_value="https://idp.example.edu/auth"
        ):
            test_client.get(reverse("identity:login", kwargs={"provider_id": oidc.id}))
        attempt = OAuthAttempt.objects.filter(provider=oidc).order_by("-created_at").first()
        assert attempt is not None
        attempt.state_hash = hashlib.sha256(state.encode()).hexdigest()
        attempt.pending_launch = pending
        attempt.next_path = f"/c/{ctx.id}/"
        attempt.save(update_fields=["state_hash", "pending_launch", "next_path"])
        prof = Profile(
            external_user_id="sso-adopter",
            username="adopter",
            email="adopter@example.edu",
            name="Adopter User",
        )
        with patch.object(OidcIdentityAdapter, "exchange", return_value=prof):
            return test_client.get(
                reverse("identity:callback", kwargs={"provider_id": oidc.id}),
                {"code": "code", "state": state},
            )

    # 1. Cancel leaves the orphan LTIIdentity and club membership untouched.
    cancel_client = Client()
    redir = start_callback(cancel_client, "st-orphan-cancel", "sub-orphan")
    assert redir.status_code == 302
    assert redir["Location"] == reverse("identity:confirm_link")
    prompt = cancel_client.get(reverse("identity:confirm_link"))
    assert prompt.status_code == 200
    tok = re.search(rb'name="token"\s+value="([^"]+)"', prompt.content)
    assert tok is not None

    cancel_res = cancel_client.post(
        reverse("identity:confirm_link"),
        {"token": tok.group(1).decode("ascii"), "decision": "cancel"},
    )
    assert cancel_res.status_code == 302
    assert cancel_res["Location"] == "/login"
    assert "_auth_user_id" not in cancel_client.session
    orphan_identity.refresh_from_db()
    orphan_user.refresh_from_db()
    assert orphan_identity.user_id == orphan_user.pk
    assert orphan_user.is_active is True
    assert Membership.objects.filter(organization=club, user=orphan_user).exists()

    # 2. Confirm adopts the orphan LTIIdentity + membership onto the SSO user.
    confirm_client = Client()
    redir2 = start_callback(confirm_client, "st-orphan-confirm", "sub-orphan")
    assert redir2.status_code == 302
    assert redir2["Location"] == reverse("identity:confirm_link")
    prompt2 = confirm_client.get(reverse("identity:confirm_link"))
    assert prompt2.status_code == 200
    tok2 = re.search(rb'name="token"\s+value="([^"]+)"', prompt2.content)
    assert tok2 is not None

    confirm_res = confirm_client.post(
        reverse("identity:confirm_link"),
        {"token": tok2.group(1).decode("ascii"), "decision": "confirm"},
    )
    assert confirm_res.status_code == 302
    assert confirm_res["Location"] == f"/c/{ctx.id}/"
    adopter_id = confirm_client.session.get("_auth_user_id")
    assert adopter_id is not None
    orphan_identity.refresh_from_db()
    orphan_user.refresh_from_db()
    assert str(orphan_identity.user_id) == str(adopter_id)
    assert orphan_user.is_active is False
    assert Membership.objects.filter(organization=club, user_id=adopter_id).exists()

    # 3. A non-orphan LTIIdentity conflict still refuses adoption with 409.
    non_orphan_owner = User.objects.create_user(
        email="owner@example.edu", display_name="Real Owner"
    )
    LTIIdentity.objects.create(registration=reg, subject="sub-owned", user=non_orphan_owner)
    conflict_client = Client()
    conflict_res = start_callback(conflict_client, "st-non-orphan", "sub-owned")
    assert conflict_res.status_code == 409
    assert LTIIdentity.objects.get(registration=reg, subject="sub-owned").user_id == (
        non_orphan_owner.pk
    )
