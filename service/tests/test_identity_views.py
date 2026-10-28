"""Integration and security tests for engage.identity HTTP views."""

import hashlib
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from engage.identity.adapters.base import Profile
from engage.identity.adapters.openedx import OpenEdxOAuthAdapter, OpenEdxOAuthError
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
