"""Unit tests for identity services and Open edX OAuth2 adapter."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db.models import QuerySet

from engage.events.models import Attendance, Event, Registration
from engage.http_guard import GuardedResponse, GuardError
from engage.identity.adapters import get_adapter
from engage.identity.adapters.base import Profile
from engage.identity.adapters.openedx import (
    MAX_BODY_BYTES,
    OpenEdxOAuthAdapter,
    OpenEdxOAuthError,
    _http,
)
from engage.identity.models import LoginProvider, ProviderAccount
from engage.identity.services import (
    IdentityConflictError,
    InactiveUserError,
    attach_lti_identity,
    resolve_lti_only_user,
    resolve_provider_user,
)
from engage.lti.models import (
    LaunchGrant,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    PendingLaunch,
)
from engage.organizations.models import Membership, Organization

User = get_user_model()


@pytest.fixture
def login_provider(db: None) -> LoginProvider:
    """Provide an enabled Open edX login provider."""
    return LoginProvider.objects.create(
        kind="openedx",
        name="Open edX Campus",
        base_url="https://lms.example.edu",
        client_id="engage-client-id",
        client_secret_env="TEST_SECRET_KEY_ENV",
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
def lti_deployment(db: None, lti_registration: LTIRegistration) -> LTIDeployment:
    """Provide an LTI deployment."""
    return LTIDeployment.objects.create(
        registration=lti_registration,
        deployment_id="1",
    )


@pytest.fixture
def pending_launch(
    db: None, lti_registration: LTIRegistration, lti_deployment: LTIDeployment
) -> PendingLaunch:
    """Provide an active PendingLaunch."""
    now = datetime.now(tz=UTC)
    return PendingLaunch.objects.create(
        token_hash="token" * 12 + "1234",
        correlation_hash="corr" * 16,
        registration=lti_registration,
        deployment=lti_deployment,
        subject="sub-learner-100",
        resource_link_id="rl-100",
        recognized_roles=["Learner"],
        display_name="Alice Learner",
        email="alice@example.edu",
        expires_at=now + timedelta(minutes=5),
    )


@pytest.fixture
def organization(db: None) -> Organization:
    """Provide a sample organization."""
    return Organization.objects.create(
        name="Robotics Club",
        slug="robotics-club",
    )


@pytest.fixture
def event(db: None, organization: Organization) -> Event:
    """Provide a sample event."""
    creator = User.objects.create_user(email="creator@example.edu")
    now = datetime.now(tz=UTC)
    return Event.objects.create(
        organization=organization,
        creator=creator,
        title="Intro Meeting",
        starts_at=now + timedelta(hours=1),
        ends_at=now + timedelta(hours=2),
    )


# -----------------------------------------------------------------------------
# resolve_provider_user tests
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_resolve_provider_user_creates_new_user(login_provider: LoginProvider) -> None:
    """Verify new user and provider account creation from profile."""
    profile = Profile(
        external_user_id="12345",
        username="alice",
        email="alice@example.edu",
        name="Alice Doe",
    )
    user = resolve_provider_user(login_provider, profile)

    assert user.email == "alice@example.edu"
    assert user.display_name == "Alice Doe"

    account = ProviderAccount.objects.get(provider=login_provider, external_user_id="12345")
    assert account.user == user
    assert account.username == "alice"
    assert account.last_login_at is not None


@pytest.mark.django_db
def test_resolve_provider_user_never_links_by_email(login_provider: LoginProvider) -> None:
    """Verify email collision creates a separate user with email=None."""
    # Existing user with the same email
    existing = User.objects.create_user(
        email="shared@example.edu",
        display_name="Existing User",
    )

    profile = Profile(
        external_user_id="99999",
        username="newuser",
        email="shared@example.edu",
        name="New User",
    )
    resolved = resolve_provider_user(login_provider, profile)

    assert resolved.pk != existing.pk
    assert resolved.email is None
    assert resolved.display_name == "New User"


@pytest.mark.django_db
def test_resolve_provider_user_email_case_insensitive_match(login_provider: LoginProvider) -> None:
    """Verify email collision check is case-insensitive."""
    User.objects.create_user(
        email="Alice@Example.EDU",
        display_name="Alice Senior",
    )
    profile = Profile(
        external_user_id="10101",
        username="alice2",
        email="alice@example.edu",
        name="Alice Junior",
    )
    resolved = resolve_provider_user(login_provider, profile)
    assert resolved.email is None
    assert resolved.display_name == "Alice Junior"


@pytest.mark.django_db
def test_resolve_provider_user_email_race_condition_falls_back_to_none_email(
    login_provider: LoginProvider,
) -> None:
    """Verify that an email collision IntegrityError creates user with email=None."""
    from django.db import IntegrityError

    profile = Profile(
        external_user_id="race-user-1",
        username="racer",
        email="racer@example.edu",
        name="Racer",
    )

    original_create_user = User.objects.create_user
    attempt = 0

    def mock_create_user(*args, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            raise IntegrityError("duplicate key value violates unique constraint on email")
        return original_create_user(*args, **kwargs)

    with patch.object(User.objects, "create_user", side_effect=mock_create_user):
        resolved = resolve_provider_user(login_provider, profile)

    assert resolved.email is None
    assert resolved.display_name == "Racer"
    account = ProviderAccount.objects.get(provider=login_provider, external_user_id="race-user-1")
    assert account.user == resolved


@pytest.mark.django_db
def test_resolve_provider_user_existing_match_and_update(login_provider: LoginProvider) -> None:
    """Verify existing account updates last_login_at and username."""
    user = User.objects.create_user(email="alice@example.edu", display_name="Alice")
    account = ProviderAccount.objects.create(
        provider=login_provider,
        external_user_id="12345",
        user=user,
        username="alice_old",
    )

    profile = Profile(
        external_user_id="12345",
        username="alice_new",
        email="alice@example.edu",
        name="Alice",
    )
    resolved = resolve_provider_user(login_provider, profile)

    assert resolved == user
    account.refresh_from_db()
    assert account.username == "alice_new"
    assert account.last_login_at is not None


@pytest.mark.django_db
def test_resolve_provider_user_inactive_raises_error(login_provider: LoginProvider) -> None:
    """Verify inactive user raises InactiveUserError."""
    user = User.objects.create_user(email="banned@example.edu", is_active=False)
    ProviderAccount.objects.create(
        provider=login_provider,
        external_user_id="banned_id",
        user=user,
    )

    profile = Profile(
        external_user_id="banned_id",
        username="banned",
        email="banned@example.edu",
        name="Banned",
    )
    with pytest.raises(InactiveUserError):
        resolve_provider_user(login_provider, profile)


@pytest.mark.django_db
def test_resolve_provider_user_reused_email_never_reaches_existing_account(
    login_provider: LoginProvider,
) -> None:
    """Verify a new external id claiming an existing user's email gets a separate user."""
    victim = User.objects.create_user(email="victim@example.edu", display_name="Victim")
    victim_account = ProviderAccount.objects.create(
        provider=login_provider,
        external_user_id="5",
        user=victim,
        username="victim",
    )

    profile = Profile(
        external_user_id="7",
        username="attacker",
        email="victim@example.edu",
        name="Attacker",
    )
    resolved = resolve_provider_user(login_provider, profile)

    assert resolved.pk != victim.pk
    assert resolved.email is None
    victim_account.refresh_from_db()
    assert victim_account.user == victim
    assert victim_account.external_user_id == "5"


@pytest.mark.django_db
def test_resolve_provider_user_reused_username_never_reaches_existing_account(
    login_provider: LoginProvider,
) -> None:
    """Verify a new external id reusing an existing account's username gets a separate user."""
    victim = User.objects.create_user(email="victim@example.edu", display_name="Victim")
    victim_account = ProviderAccount.objects.create(
        provider=login_provider,
        external_user_id="5",
        user=victim,
        username="victim",
    )

    profile = Profile(
        external_user_id="7",
        username="victim",
        email="attacker@example.edu",
        name="Attacker",
    )
    resolved = resolve_provider_user(login_provider, profile)

    assert resolved.pk != victim.pk
    assert resolved.email == "attacker@example.edu"
    victim_account.refresh_from_db()
    assert victim_account.user == victim
    assert victim_account.external_user_id == "5"


@pytest.mark.django_db
def test_resolve_provider_user_returning_id_keeps_user_and_linkage(
    login_provider: LoginProvider,
) -> None:
    """Verify a returning external id refreshes the username only, never email or linkage."""
    user = User.objects.create_user(email="old@example.edu", display_name="Old Name")
    account = ProviderAccount.objects.create(
        provider=login_provider,
        external_user_id="5",
        user=user,
        username="old_name",
    )

    profile = Profile(
        external_user_id="5",
        username="new_name",
        email="new@example.edu",
        name="New Name",
    )
    resolved = resolve_provider_user(login_provider, profile)

    assert resolved == user
    user.refresh_from_db()
    assert user.email == "old@example.edu"
    account.refresh_from_db()
    assert account.external_user_id == "5"
    assert account.username == "new_name"
    assert account.last_login_at is not None


# -----------------------------------------------------------------------------
# attach_lti_identity tests
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_attach_lti_identity_new(pending_launch: PendingLaunch) -> None:
    """Verify creating a new LTIIdentity for an OAuth user."""
    user = User.objects.create_user(email="user@example.edu", display_name="User")
    attached = attach_lti_identity(pending_launch, user)

    assert attached == user
    identity = LTIIdentity.objects.get(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
    )
    assert identity.user == user


@pytest.mark.django_db
def test_attach_lti_identity_existing_same_user(pending_launch: PendingLaunch) -> None:
    """Verify returning the same user when identity is already bound."""
    user = User.objects.create_user(email="user@example.edu")
    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
        user=user,
    )

    attached = attach_lti_identity(pending_launch, user)
    assert attached == user


@pytest.mark.django_db
def test_attach_lti_identity_adopt_transfers_associations_and_deactivates_orphan(
    pending_launch: PendingLaunch, organization: Organization, event: Event
) -> None:
    """Verify adoption transfers memberships/registrations and deactivates orphan user."""
    # 1. Create legacy LTI-only user (no ProviderAccount)
    legacy_user = User.objects.create_user(email=None, display_name="Legacy LTI User")
    identity = LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
        user=legacy_user,
    )

    # Legacy user has membership, registration, attendance, and grant
    Membership.objects.create(
        organization=organization,
        user=legacy_user,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )
    reg = Registration.objects.create(event=event, user=legacy_user)
    Attendance.objects.create(registration=reg)

    now = datetime.now(tz=UTC)
    grant = LaunchGrant.objects.create(
        user=legacy_user,
        session_key="hash123",
        registration=pending_launch.registration,
        deployment=pending_launch.deployment,
        resource_link_id="rl-100",
        expires_at=now + timedelta(hours=1),
    )

    # 2. OAuth user attaches
    oauth_user = User.objects.create_user(email="oauth@example.edu", display_name="OAuth User")
    attached = attach_lti_identity(pending_launch, oauth_user)

    assert attached == oauth_user

    # Identity repointed
    identity.refresh_from_db()
    assert identity.user == oauth_user

    # Associations transferred
    assert Membership.objects.get(organization=organization).user == oauth_user
    assert Registration.objects.get(event=event).user == oauth_user
    assert Attendance.objects.get(registration=reg).registration.user == oauth_user
    grant.refresh_from_db()
    assert grant.user == oauth_user

    # Orphan user deactivated
    legacy_user.refresh_from_db()
    assert not legacy_user.is_active


@pytest.mark.django_db
def test_attach_lti_identity_adopt_refuses_on_membership_conflict(
    pending_launch: PendingLaunch, organization: Organization
) -> None:
    """Verify adoption refuses when both users belong to the same organization."""
    legacy_user = User.objects.create_user(email=None)
    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
        user=legacy_user,
    )
    Membership.objects.create(
        organization=organization,
        user=legacy_user,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )

    oauth_user = User.objects.create_user(email="oauth@example.edu")
    Membership.objects.create(
        organization=organization,
        user=oauth_user,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )

    with pytest.raises(IdentityConflictError, match="Conflicting organization memberships"):
        attach_lti_identity(pending_launch, oauth_user)


@pytest.mark.django_db
def test_attach_lti_identity_refuses_when_bound_to_different_oauth_user(
    pending_launch: PendingLaunch, login_provider: LoginProvider
) -> None:
    """Verify refusal if identity already belongs to another user with a ProviderAccount."""
    first_oauth_user = User.objects.create_user(email="user1@example.edu")
    ProviderAccount.objects.create(
        provider=login_provider,
        external_user_id="ext-1",
        user=first_oauth_user,
    )
    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
        user=first_oauth_user,
    )

    second_oauth_user = User.objects.create_user(email="user2@example.edu")
    ProviderAccount.objects.create(
        provider=login_provider,
        external_user_id="ext-2",
        user=second_oauth_user,
    )

    with pytest.raises(IdentityConflictError, match="bound to an active registered account"):
        attach_lti_identity(pending_launch, second_oauth_user)


# -----------------------------------------------------------------------------
# resolve_lti_only_user tests
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_resolve_lti_only_user(pending_launch: PendingLaunch) -> None:
    """Verify launch-only user creation and resolution."""
    # 1. First launch creates a new launch-only user
    user = resolve_lti_only_user(pending_launch)
    assert user.email is None
    assert user.display_name == pending_launch.display_name

    identity = LTIIdentity.objects.get(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
    )
    assert identity.user == user

    # 2. Subsequent launch returns the same user
    user2 = resolve_lti_only_user(pending_launch)
    assert user2 == user


@pytest.mark.django_db
def test_resolve_lti_only_user_inactive_raises_error(pending_launch: PendingLaunch) -> None:
    """Verify deactivated user raises InactiveUserError."""
    user = resolve_lti_only_user(pending_launch)
    user.is_active = False
    user.save(update_fields=["is_active"])

    with pytest.raises(InactiveUserError, match="User account is inactive."):
        resolve_lti_only_user(pending_launch)


@pytest.mark.django_db
def test_openedx_oauth_adapter_backend_base_url(login_provider: LoginProvider) -> None:
    """Verify internal_base_url is used for backend endpoints when present."""
    login_provider.base_url = "https://lms.public.edu/"
    login_provider.internal_base_url = "http://lms:8000/"
    adapter = OpenEdxOAuthAdapter(login_provider)

    assert adapter.base_url == "https://lms.public.edu"
    assert adapter.backend_base_url == "http://lms:8000"
    assert adapter.authorize_endpoint == "https://lms.public.edu/oauth2/authorize"
    assert adapter.token_endpoint == "http://lms:8000/oauth2/access_token"
    assert adapter.jwks_endpoint == "http://lms:8000/auth/jwks.json"
    assert adapter.user_api_endpoint == "http://lms:8000/api/user/v1/me"


@pytest.mark.django_db
def test_openedx_oauth_adapter_backend_base_url_default(login_provider: LoginProvider) -> None:
    """Verify base_url is used when internal_base_url is empty."""
    login_provider.base_url = "https://lms.public.edu/"
    login_provider.internal_base_url = ""
    adapter = OpenEdxOAuthAdapter(login_provider)

    assert adapter.backend_base_url == "https://lms.public.edu"
    assert adapter.token_endpoint == "https://lms.public.edu/oauth2/access_token"


# -----------------------------------------------------------------------------
# OpenEdxOAuthAdapter tests
# -----------------------------------------------------------------------------


def _generate_rsa_key_pair() -> tuple[rsa.RSAPrivateKey, dict[str, str]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    from jwt.algorithms import RSAAlgorithm

    jwk_dict = RSAAlgorithm.to_jwk(public_key, as_dict=True)
    jwk_dict["kid"] = "test-key-id-1"
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "RS512"
    return private_key, jwk_dict


@pytest.mark.django_db
def test_openedx_adapter_authorize_url(login_provider: LoginProvider) -> None:
    """Verify authorize_url builds the expected Open edX OAuth2 URL."""
    adapter = get_adapter(login_provider)
    url = adapter.authorize_url(
        state="state123",
        code_challenge="challenge456",
        redirect_uri="https://engage.example.edu/auth/callback/",
    )

    assert "https://lms.example.edu/oauth2/authorize" in url
    assert "client_id=engage-client-id" in url
    assert "response_type=code" in url
    assert "code_challenge=challenge456" in url
    assert "code_challenge_method=S256" in url
    assert "state=state123" in url


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("lms_user_id", "expected"),
    [
        ("", "confirm_required"),
        ("Alice_EdX", "verified"),
        ("bob", "mismatch"),
    ],
)
def test_openedx_launch_subject_requires_confirmation_without_username(
    login_provider: LoginProvider, lms_user_id: str, expected: str
) -> None:
    """A launch without the LTI username claim cannot prove the learner, so it needs confirming."""
    adapter = OpenEdxOAuthAdapter(login_provider)
    profile = Profile(
        external_user_id="42", username="alice_edx", email="alice@example.edu", name="Alice"
    )
    pending = PendingLaunch(lms_user_id=lms_user_id)
    assert adapter.verify_launch_subject(profile, pending) == expected


@pytest.mark.django_db
def test_openedx_adapter_exchange_with_verified_jwt(
    login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify exchange decoding a signed JWT against platform JWKS."""
    cache.clear()
    monkeypatch.setenv("TEST_SECRET_KEY_ENV", "dummy-secret")

    private_key, jwk = _generate_rsa_key_pair()
    jwks_data = {"keys": [jwk]}

    # Generate test JWT
    now = datetime.now(tz=UTC)
    claims = {
        "iss": "https://lms.example.edu/oauth2",
        # The LMS sets aud to its JWT_AUDIENCE, never the client id.
        "aud": "openedx",
        "sub": "edx-user-12345",
        "user_id": 12345,
        "preferred_username": "janedoe",
        "email": "jane@example.edu",
        "name": "Jane Doe",
        "administrator": True,  # Must be ignored!
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    encoded_jwt = jwt.encode(
        claims,
        private_key,
        algorithm="RS512",
        headers={"kid": "test-key-id-1"},
    )

    calls: list[tuple[str, str, dict[str, Any]]] = []

    def mock_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        calls.append((method, url, kwargs))
        if "jwks.json" in url:
            return GuardedResponse(200, json.dumps(jwks_data).encode(), {})
        if url.endswith("/oauth2/access_token"):
            return GuardedResponse(
                200,
                json.dumps({"access_token": encoded_jwt, "token_type": "JWT"}).encode(),
                {},
            )
        raise ValueError(f"Unexpected {method} {url}")

    adapter = OpenEdxOAuthAdapter(login_provider)
    assert adapter._use_guard is True

    with patch("engage.identity.adapters.openedx.guarded_request", side_effect=mock_guarded):
        profile = adapter.exchange(
            code="test_code",
            code_verifier="test_verifier",
            redirect_uri="https://engage.example.edu/auth/callback/",
        )

    token_call = next(c for c in calls if c[1].endswith("/oauth2/access_token"))
    form = parse_qs(token_call[2]["body"].decode())
    assert form["token_type"] == ["jwt"]
    assert form["asymmetric_jwt"] == ["true"]
    assert all(call[2]["max_bytes"] == MAX_BODY_BYTES for call in calls)
    # Verified locally, so the User API is never called.
    assert not any("/api/user/v1/" in call[1] for call in calls)
    assert profile.external_user_id == "12345"
    assert profile.username == "janedoe"
    assert profile.email == "jane@example.edu"
    assert profile.name == "Jane Doe"


def _user_api_guarded(
    me_username: str,
    account: dict[str, object],
    *,
    access_token: str = "token_xyz",
    token_type: str = "Bearer",
    calls: list[tuple[str, str, dict[str, Any]]] | None = None,
) -> Any:
    """Build a guarded_request stand-in: JWKS 404, token endpoint, /me, and /accounts."""

    def mock_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        if calls is not None:
            calls.append((method, url, kwargs))
        if "jwks.json" in url:
            return GuardedResponse(404, b"", {})
        if url.endswith("/oauth2/access_token"):
            return GuardedResponse(
                200,
                json.dumps({"access_token": access_token, "token_type": token_type}).encode(),
                {},
            )
        if url.endswith("/api/user/v1/me"):
            return GuardedResponse(200, json.dumps({"username": me_username}).encode(), {})
        if "/api/user/v1/accounts/" in url:
            return GuardedResponse(200, json.dumps(account).encode(), {})
        raise ValueError(f"Unexpected {method} {url}")

    return mock_guarded


@pytest.mark.django_db
@pytest.mark.parametrize(("token_type", "scheme"), [("Bearer", "Bearer"), ("JWT", "JWT")])
def test_openedx_adapter_exchange_fallback_to_user_api(
    login_provider: LoginProvider,
    monkeypatch: pytest.MonkeyPatch,
    token_type: str,
    scheme: str,
) -> None:
    """Verify fallback reads username from /me and id from accounts, using the token's scheme."""
    cache.clear()
    monkeypatch.setenv("TEST_SECRET_KEY_ENV", "dummy-secret")
    account = {
        "id": 9876,
        "username": "api_user",
        "email": "api@example.edu",
        "name": "API User",
    }
    calls: list[tuple[str, str, dict[str, Any]]] = []
    mock_guarded = _user_api_guarded("api_user", account, token_type=token_type, calls=calls)

    adapter = OpenEdxOAuthAdapter(login_provider)

    with patch("engage.identity.adapters.openedx.guarded_request", side_effect=mock_guarded):
        profile = adapter.exchange(
            code="test_code",
            code_verifier="test_verifier",
            redirect_uri="https://engage.example.edu/auth/callback/",
        )

    assert profile.external_user_id == "9876"
    assert profile.username == "api_user"
    assert profile.email == "api@example.edu"
    assert profile.name == "API User"
    # Without a published JWKS the token is not asymmetric, so the request must not ask for it.
    token_call = next(c for c in calls if c[1].endswith("/oauth2/access_token"))
    assert b"asymmetric_jwt" not in token_call[2]["body"]
    user_api_calls = [c for c in calls if "/api/user/v1/" in c[1]]
    assert [c[1] for c in user_api_calls] == [
        "https://lms.example.edu/api/user/v1/me",
        "https://lms.example.edu/api/user/v1/accounts/api_user",
    ]
    for call in user_api_calls:
        assert call[2]["headers"] == {"Authorization": f"{scheme} token_xyz"}


@pytest.mark.django_db
def test_openedx_adapter_fallback_rejects_account_for_other_user(
    login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify an accounts response naming a different user than /me is rejected."""
    cache.clear()
    monkeypatch.setenv("TEST_SECRET_KEY_ENV", "dummy-secret")
    mock_guarded = _user_api_guarded("learner", {"id": 9999, "username": "someone_else"})

    adapter = OpenEdxOAuthAdapter(login_provider)
    with (
        patch("engage.identity.adapters.openedx.guarded_request", side_effect=mock_guarded),
        pytest.raises(OpenEdxOAuthError, match="different username than /me"),
    ):
        adapter.exchange(
            code="test_code",
            code_verifier="test_verifier",
            redirect_uri="https://engage.example.edu/auth/callback/",
        )


@pytest.mark.django_db
def test_openedx_adapter_exchange_failure_raises_error(login_provider: LoginProvider) -> None:
    """Verify failed token exchange raises OpenEdxOAuthError."""
    adapter = OpenEdxOAuthAdapter(login_provider)
    with (
        patch.object(OpenEdxOAuthAdapter, "_get_jwks", return_value=None),
        patch(
            "engage.identity.adapters.openedx.guarded_request",
            side_effect=GuardError("connection_failed"),
        ),
        pytest.raises(OpenEdxOAuthError, match="Failed to exchange authorization code"),
    ):
        adapter.exchange(
            code="invalid_code",
            code_verifier="verifier",
            redirect_uri="https://engage.example.edu/auth/callback/",
        )


@pytest.mark.django_db
def test_attach_lti_identity_refuses_adoption_of_user_with_email_or_staff(
    pending_launch: PendingLaunch,
) -> None:
    """Verify refusal if the existing identity has an email or staff authority."""
    # User with email
    user_with_email = User.objects.create_user(email="real_user@example.edu")
    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject="sub-email",
        user=user_with_email,
    )
    pending_launch.subject = "sub-email"
    oauth_user = User.objects.create_user(email="oauth_new@example.edu")

    with pytest.raises(IdentityConflictError, match="bound to an active registered account"):
        attach_lti_identity(pending_launch, oauth_user)

    # User with staff authority
    staff_user = User.objects.create_user(email=None, is_staff=True)
    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject="sub-staff",
        user=staff_user,
    )
    pending_launch.subject = "sub-staff"
    with pytest.raises(IdentityConflictError, match="bound to an active registered account"):
        attach_lti_identity(pending_launch, oauth_user)

    # Deactivated user cannot be adopted
    inactive_user = User.objects.create_user(email=None, is_active=False)
    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject="sub-inactive",
        user=inactive_user,
    )
    pending_launch.subject = "sub-inactive"
    with pytest.raises(IdentityConflictError, match="bound to an active registered account"):
        attach_lti_identity(pending_launch, oauth_user)


@pytest.mark.django_db
def test_attach_lti_identity_adopt_refuses_on_registration_conflict(
    pending_launch: PendingLaunch, event: Event
) -> None:
    """Verify adoption refuses when both users are registered for the same event."""
    legacy_user = User.objects.create_user(email=None)
    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
        user=legacy_user,
    )
    Registration.objects.create(event=event, user=legacy_user)

    oauth_user = User.objects.create_user(email="oauth@example.edu")
    Registration.objects.create(event=event, user=oauth_user)

    with pytest.raises(IdentityConflictError, match="Conflicting event registrations"):
        attach_lti_identity(pending_launch, oauth_user)


@pytest.mark.django_db
def test_openedx_adapter_expired_jwt_rejected(
    login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify expired JWT is rejected and falls back to user API."""
    cache.clear()
    monkeypatch.setenv("TEST_SECRET_KEY_ENV", "dummy-secret")

    private_key, jwk = _generate_rsa_key_pair()
    jwks_data = {"keys": [jwk]}

    account = {"id": 555, "username": "expired_jwt_fallback"}
    now = datetime.now(tz=UTC)
    claims = {
        "iss": "https://lms.example.edu/oauth2",
        "aud": "openedx",
        "sub": "edx-user-555",
        "user_id": 555,
        "exp": int((now - timedelta(minutes=10)).timestamp()),  # EXPIRED!
    }
    expired_jwt = jwt.encode(
        claims, private_key, algorithm="RS512", headers={"kid": "test-key-id-1"}
    )
    user_api_guarded = _user_api_guarded(
        "expired_jwt_fallback",
        account,
        access_token=expired_jwt,
        token_type="Bearer",
    )

    def mock_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        if "jwks.json" in url:
            return GuardedResponse(200, json.dumps(jwks_data).encode(), {})
        return user_api_guarded(method, url, **kwargs)

    adapter = OpenEdxOAuthAdapter(login_provider)
    with patch("engage.identity.adapters.openedx.guarded_request", side_effect=mock_guarded):
        profile = adapter.exchange(
            code="test_code",
            code_verifier="test_verifier",
            redirect_uri="https://engage.example.edu/auth/callback/",
        )

    assert profile.external_user_id == "555"
    assert profile.username == "expired_jwt_fallback"


@pytest.mark.django_db
def test_openedx_adapter_jwks_negative_caching(
    login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify negative caching stores failed JWKS lookups to avoid hammering."""
    cache.clear()
    call_count = 0

    def mock_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        nonlocal call_count
        call_count += 1
        return GuardedResponse(404, b"", {})

    adapter = OpenEdxOAuthAdapter(login_provider)
    with patch("engage.identity.adapters.openedx.guarded_request", side_effect=mock_guarded):
        res1 = adapter._get_jwks()
        res2 = adapter._get_jwks()

    assert res1 is None
    assert res2 is None
    # Network hit only once due to 60-second negative caching
    assert call_count == 1


@pytest.mark.django_db
def test_openedx_adapter_refuses_ssrf_redirects_and_oversized_responses(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Public Open edX refuses private IPs; internal_base_url enforces redirect/size bounds."""
    monkeypatch.setenv("TEST_SECRET_KEY_ENV", "dummy-secret")
    settings.DEBUG = False
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = False

    private_provider = LoginProvider.objects.create(
        kind="openedx",
        name="Private Open edX",
        base_url="https://10.0.0.5",
        client_id="cid",
        client_secret_env="TEST_SECRET_KEY_ENV",
    )
    private_adapter = OpenEdxOAuthAdapter(private_provider)
    assert private_adapter._use_guard is True
    with patch("engage.http_guard._connection_pool") as mock_pool:
        with pytest.raises(OpenEdxOAuthError, match="host_refused"):
            private_adapter.exchange("code", "verifier", "https://engage.example.edu/cb/")
        assert mock_pool.call_count == 0

    internal_provider = LoginProvider.objects.create(
        kind="openedx",
        name="Tutor Open edX",
        base_url="https://lms.example.edu",
        internal_base_url="http://lms:8000",
        client_id="cid",
        client_secret_env="TEST_SECRET_KEY_ENV",
    )
    internal_adapter = OpenEdxOAuthAdapter(internal_provider)
    assert internal_adapter._use_guard is False

    redirect_resp = MagicMock()
    redirect_resp.__enter__.return_value = redirect_resp
    redirect_resp.__exit__.return_value = False
    redirect_resp.status_code = 302
    redirect_resp.headers = {}

    with (
        patch("engage.identity.adapters.openedx.guarded_request") as mock_guard,
        patch(
            "engage.identity.adapters.openedx.requests.Session.request",
            return_value=redirect_resp,
        ) as mock_req,
        pytest.raises(OpenEdxOAuthError, match="redirected unexpectedly"),
    ):
        _http("GET", internal_adapter.user_api_endpoint, guarded=internal_adapter._use_guard)
    assert mock_guard.call_count == 0
    assert mock_req.call_args.kwargs["allow_redirects"] is False

    oversized_resp = MagicMock()
    oversized_resp.__enter__.return_value = oversized_resp
    oversized_resp.__exit__.return_value = False
    oversized_resp.status_code = 200
    oversized_resp.headers = {}
    oversized_resp.iter_content.return_value = [b"x" * (MAX_BODY_BYTES + 1)]

    with (
        patch(
            "engage.identity.adapters.openedx.requests.Session.request",
            return_value=oversized_resp,
        ),
        pytest.raises(OpenEdxOAuthError, match="too large"),
    ):
        _http("GET", internal_adapter.user_api_endpoint, guarded=internal_adapter._use_guard)


@pytest.mark.django_db
def test_resolve_lti_only_user_concurrent_integrity_error_recovery(
    pending_launch: PendingLaunch,
) -> None:
    """Verify that IntegrityError in resolve_lti_only_user rolls back savepoint and recovers."""
    concurrent_user = User.objects.create_user(
        email=None,
        display_name="Concurrently Created Learner",
    )
    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
        user=concurrent_user,
    )

    state = {"first_calls": 0}
    real_first = QuerySet.first

    def mock_first(self: QuerySet[LTIIdentity]) -> LTIIdentity | None:
        state["first_calls"] += 1
        if state["first_calls"] == 1 and self.model == LTIIdentity:
            return None
        return real_first(self)

    with patch.object(QuerySet, "first", mock_first):
        resolved = resolve_lti_only_user(pending_launch)

    assert resolved == concurrent_user
    # Savepoint rollback must have undone the uncommitted learner user
    assert not User.objects.filter(display_name=pending_launch.display_name).exists()


@pytest.mark.django_db
def test_resolve_lti_only_user_concurrent_integrity_error_inactive_user(
    pending_launch: PendingLaunch,
) -> None:
    """Verify that concurrent creation of an inactive user raises InactiveUserError."""
    inactive_user = User.objects.create_user(
        email=None,
        display_name="Deactivated Concurrent User",
        is_active=False,
    )
    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
        user=inactive_user,
    )

    state = {"first_calls": 0}
    real_first = QuerySet.first

    def mock_first(self: QuerySet[LTIIdentity]) -> LTIIdentity | None:
        state["first_calls"] += 1
        if state["first_calls"] == 1 and self.model == LTIIdentity:
            return None
        return real_first(self)

    with patch.object(QuerySet, "first", mock_first):
        with pytest.raises(InactiveUserError, match="User account is inactive."):
            resolve_lti_only_user(pending_launch)


@pytest.mark.django_db
def test_attach_lti_identity_concurrent_integrity_error_same_user(
    pending_launch: PendingLaunch,
) -> None:
    """Verify attach_lti_identity recovers when concurrent worker attached same user."""
    oauth_user = User.objects.create_user(
        email="concurrent_oauth@campus.edu",
        display_name="OAuth User",
    )
    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
        user=oauth_user,
    )

    state = {"first_calls": 0}
    real_first = QuerySet.first

    def mock_first(self: QuerySet[LTIIdentity]) -> LTIIdentity | None:
        state["first_calls"] += 1
        if state["first_calls"] == 1 and self.model == LTIIdentity:
            return None
        return real_first(self)

    with patch.object(QuerySet, "first", mock_first):
        result = attach_lti_identity(pending_launch, oauth_user)

    assert result == oauth_user


@pytest.mark.django_db
def test_attach_lti_identity_concurrent_integrity_error_orphan_adoption(
    pending_launch: PendingLaunch,
) -> None:
    """Verify attach_lti_identity adopts orphan user when concurrent worker created orphan."""
    oauth_user = User.objects.create_user(
        email="adopter@campus.edu",
        display_name="Adopter User",
    )
    orphan_user = User.objects.create_user(
        email=None,
        display_name="Orphan To Adopt",
    )
    org = Organization.objects.create(name="Orphan Club", slug="orphan-club")
    Membership.objects.create(organization=org, user=orphan_user, role=Membership.Role.MEMBER)

    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
        user=orphan_user,
    )

    state = {"first_calls": 0}
    real_first = QuerySet.first

    def mock_first(self: QuerySet[LTIIdentity]) -> LTIIdentity | None:
        state["first_calls"] += 1
        if state["first_calls"] == 1 and self.model == LTIIdentity:
            return None
        return real_first(self)

    with patch.object(QuerySet, "first", mock_first):
        result = attach_lti_identity(pending_launch, oauth_user)

    assert result == oauth_user
    orphan_user.refresh_from_db()
    assert orphan_user.is_active is False
    assert Membership.objects.filter(organization=org, user=oauth_user).exists()


@pytest.mark.django_db
def test_attach_lti_identity_concurrent_integrity_error_inactive_orphan_rejected(
    pending_launch: PendingLaunch,
) -> None:
    """Verify attach_lti_identity rejects inactive orphan when concurrently created."""
    oauth_user = User.objects.create_user(
        email="adopter2@campus.edu",
        display_name="Adopter User 2",
    )
    inactive_orphan = User.objects.create_user(
        email=None,
        display_name="Inactive Orphan",
        is_active=False,
    )
    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
        user=inactive_orphan,
    )

    state = {"first_calls": 0}
    real_first = QuerySet.first

    def mock_first(self: QuerySet[LTIIdentity]) -> LTIIdentity | None:
        state["first_calls"] += 1
        if state["first_calls"] == 1 and self.model == LTIIdentity:
            return None
        return real_first(self)

    with patch.object(QuerySet, "first", mock_first):
        with pytest.raises(IdentityConflictError, match="bound to an active registered account"):
            attach_lti_identity(pending_launch, oauth_user)


@pytest.mark.django_db
def test_attach_lti_identity_locks_users_in_primary_key_order(
    pending_launch: PendingLaunch,
) -> None:
    """Verify attach_lti_identity acquires user row locks in strictly sorted primary key order."""
    import uuid

    uuid_1 = uuid.UUID("11111111-1111-1111-1111-111111111111")
    uuid_2 = uuid.UUID("22222222-2222-2222-2222-222222222222")

    # Test case 1: orphan has lower PK (uuid_1), oauth_user has higher PK (uuid_2)
    orphan_1 = User.objects.create_user(id=uuid_1, email=None, display_name="Orphan 1")
    adopter_1 = User.objects.create_user(
        id=uuid_2, email="adopter1@example.edu", display_name="Adopter 1"
    )

    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
        user=orphan_1,
    )

    locked_pks: list[Any] = []
    real_get = QuerySet.get

    def tracking_get(self: QuerySet[User], *args: Any, **kwargs: Any) -> Any:
        if self.model == User and "pk" in kwargs:
            locked_pks.append(kwargs["pk"])
        return real_get(self, *args, **kwargs)

    with patch.object(QuerySet, "get", tracking_get):
        attach_lti_identity(pending_launch, adopter_1)

    # Must be locked in sorted primary key order: [uuid_1, uuid_2]
    assert locked_pks == [uuid_1, uuid_2]

    # Test case 2: orphan has higher PK (uuid_2), oauth_user has lower PK (uuid_1)
    LTIIdentity.objects.all().delete()
    User.objects.all().delete()

    adopter_2 = User.objects.create_user(
        id=uuid_1, email="adopter2@example.edu", display_name="Adopter 2"
    )
    orphan_2 = User.objects.create_user(id=uuid_2, email=None, display_name="Orphan 2")

    LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
        user=orphan_2,
    )

    locked_pks.clear()
    with patch.object(QuerySet, "get", tracking_get):
        attach_lti_identity(pending_launch, adopter_2)

    # Must STILL be locked in sorted primary key order: [uuid_1, uuid_2]
    assert locked_pks == [uuid_1, uuid_2]


@pytest.mark.django_db
def test_attach_lti_identity_refuses_adoption_when_orphan_has_multiple_lti_identities(
    pending_launch: PendingLaunch,
) -> None:
    """Verify orphan adoption is refused if the user possesses other LTI identities (ACT-16)."""
    orphan_user = User.objects.create_user(email=None, display_name="Multi-LTI Orphan")
    primary_identity = LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject=pending_launch.subject,
        user=orphan_user,
    )
    second_identity = LTIIdentity.objects.create(
        registration=pending_launch.registration,
        subject="another-subject-456",
        user=orphan_user,
    )

    oauth_user = User.objects.create_user(
        email="adopter@example.edu",
        display_name="Adopter User",
    )

    with pytest.raises(IdentityConflictError, match="bound to an active registered account"):
        attach_lti_identity(pending_launch, oauth_user)

    # Orphan must NOT have been deactivated and identities must remain intact
    orphan_user.refresh_from_db()
    assert orphan_user.is_active is True
    primary_identity.refresh_from_db()
    assert primary_identity.user == orphan_user
    second_identity.refresh_from_db()
    assert second_identity.user == orphan_user


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["new", "same_user", "adopt_orphan"])
def test_attach_lti_identity_links_nrps_external_users_and_queues_sync_across_all_paths(
    lti_registration: LTIRegistration,
    lti_deployment: LTIDeployment,
    mode: str,
) -> None:
    """All 3 attach_lti_identity return paths link LTI_NRPS ExternalUsers and enqueue due sync."""
    from engage.connectors.models import Connector, Course, ExternalUser, SyncJob
    from engage.lti.models import LTIContext

    ctx = LTIContext.objects.create(
        deployment=lti_deployment,
        context_id="nrps-ctx-1",
        title="NRPS Course",
        label="NC1",
        nrps_memberships_url="https://lms.example.edu/nrps/1",
        nrps_versions=["2.0"],
    )
    nrps_conn = Connector.objects.create(
        kind=Connector.Kind.LTI_NRPS,
        name="NRPS",
        registration=lti_registration,
        base_url="https://lms.example.edu",
        enabled=True,
    )
    course = Course.objects.create(
        connector=nrps_conn,
        external_id="1:nrps-ctx-1",
        lti_context=ctx,
        tracked=True,
    )
    subject = f"sub-nrps-{mode}"
    oauth_user = User.objects.create_user(
        email=f"oauth-{mode}@example.edu", display_name="OAuth User"
    )

    initial_ext_user: User | None = None
    if mode == "same_user":
        LTIIdentity.objects.create(registration=lti_registration, subject=subject, user=oauth_user)
    elif mode == "adopt_orphan":
        orphan = User.objects.create_user(email=None, display_name="Orphan")
        LTIIdentity.objects.create(registration=lti_registration, subject=subject, user=orphan)
        initial_ext_user = orphan

    ext = ExternalUser.objects.create(
        connector=nrps_conn,
        external_user_id=subject,
        user=initial_ext_user,
    )
    pending = PendingLaunch.objects.create(
        token_hash=f"tok-{mode}".ljust(64, "0"),
        correlation_hash="c" * 64,
        registration=lti_registration,
        deployment=lti_deployment,
        subject=subject,
        context=ctx,
        resource_link_id="rl-1",
        expires_at=datetime.now(tz=UTC) + timedelta(minutes=5),
    )

    attached = attach_lti_identity(pending, oauth_user)
    assert attached == oauth_user

    ext.refresh_from_db()
    assert ext.user == oauth_user
    assert SyncJob.objects.filter(
        connector=nrps_conn,
        course=course,
        reason=SyncJob.Reason.LAUNCH,
        status=SyncJob.Status.QUEUED,
    ).exists()
