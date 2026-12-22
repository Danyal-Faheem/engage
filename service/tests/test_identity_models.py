"""Unit tests for engage.identity models and LTI extensions."""

from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.forms import model_to_dict
from django.test import Client
from django.urls import reverse

from engage.identity.models import LoginProvider, OAuthAttempt, ProviderAccount
from engage.lti.models import LTIDeployment, LTIRegistration, PendingLaunch

User = get_user_model()


@pytest.fixture
def test_user(db: None) -> User:
    """Provide a test user fixture."""
    return User.objects.create_user(
        email="learner@example.edu",
        display_name="Learner One",
    )


@pytest.fixture
def login_provider(db: None) -> LoginProvider:
    """Provide an enabled Open edX LoginProvider fixture."""
    return LoginProvider.objects.create(
        kind="openedx",
        name="Open edX Campus",
        base_url="https://lms.example.edu",
        client_id="engage-client-id",
        client_secret_env="TEST_LOGIN_PROVIDER_SECRET",
        enabled=True,
    )


@pytest.fixture
def lti_registration(db: None, login_provider: LoginProvider) -> LTIRegistration:
    """Provide an LTIRegistration linked to login_provider."""
    return LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-client-id",
        auth_login_url="https://lms.example.edu/api/lti_consumer/v1/login/",
        auth_token_url="https://lms.example.edu/oauth2/token/",
        platform_jwks_url="https://lms.example.edu/oauth2/jwks.json",
        login_provider=login_provider,
    )


@pytest.fixture
def lti_deployment(db: None, lti_registration: LTIRegistration) -> LTIDeployment:
    """Provide an LTIDeployment fixture."""
    return LTIDeployment.objects.create(
        registration=lti_registration,
        deployment_id="1",
    )


@pytest.mark.django_db
def test_login_provider_secret_resolution(
    login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify client_secret property resolves from environment."""
    monkeypatch.delenv("TEST_LOGIN_PROVIDER_SECRET", raising=False)
    assert login_provider.client_secret == ""

    monkeypatch.setenv("TEST_LOGIN_PROVIDER_SECRET", "super-secret-passphrase-42")
    assert login_provider.client_secret == "super-secret-passphrase-42"

    login_provider.client_secret_env = ""
    assert login_provider.client_secret == ""


@pytest.mark.django_db
def test_login_provider_str_and_repr_never_leak_secrets(
    login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify str and repr never leak secret values or secret env variables."""
    secret_value = "super-confidential-token-value"
    monkeypatch.setenv("TEST_LOGIN_PROVIDER_SECRET", secret_value)

    provider_str = str(login_provider)
    provider_repr = repr(login_provider)

    assert secret_value not in provider_str
    assert secret_value not in provider_repr
    assert "Open edX" in provider_str
    assert login_provider.name in provider_repr


@pytest.mark.django_db
def test_login_provider_validation_and_clean(login_provider: LoginProvider) -> None:
    """Verify URL normalization and blocked env var protection."""
    login_provider.base_url = "https://lms.example.edu///"
    login_provider.clean()
    assert login_provider.base_url == "https://lms.example.edu"

    # Blocked sensitive env vars
    for blocked in ("DJANGO_SECRET_KEY", "DATABASE_URL", "SECRET_KEY", "POSTGRES_PASSWORD"):
        login_provider.client_secret_env = blocked
        with pytest.raises(ValidationError):
            login_provider.clean()

    # Invalid characters in env var
    login_provider.client_secret_env = "not-valid-env-name!"
    with pytest.raises(ValidationError):
        login_provider.clean()

    # Valid custom env var
    login_provider.client_secret_env = "ENGAGE_OAUTH_OPENEDX_SECRET"
    login_provider.clean()


@pytest.mark.django_db
def test_login_provider_unique_constraint(login_provider: LoginProvider) -> None:
    """Verify (kind, base_url, client_id) unique constraint."""
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            LoginProvider.objects.create(
                kind=login_provider.kind,
                base_url=login_provider.base_url,
                client_id=login_provider.client_id,
                name="Duplicate Provider",
                client_secret_env="ANY_ENV",
            )


@pytest.mark.django_db
def test_provider_account_constraints_and_protection(
    login_provider: LoginProvider, test_user: User
) -> None:
    """Verify ProviderAccount unique constraints and protected FK deletion."""
    account = ProviderAccount.objects.create(
        provider=login_provider,
        external_user_id="edx-ext-user-99",
        user=test_user,
        username="learner_1",
    )

    assert "account for learner_1" in str(account)

    # Empty username falls back to external_user_id
    account.username = ""
    assert "account for edx-ext-user-99" in str(account)

    other_user = User.objects.create_user(
        email="other@example.edu",
        display_name="Other User",
    )
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            ProviderAccount.objects.create(
                provider=login_provider,
                external_user_id="edx-ext-user-99",
                user=other_user,
            )

    with transaction.atomic():
        with pytest.raises(IntegrityError):
            ProviderAccount.objects.create(
                provider=login_provider,
                external_user_id="edx-ext-user-different",
                user=test_user,
            )

    with pytest.raises(ProtectedError):
        login_provider.delete()

    with pytest.raises(ProtectedError):
        test_user.delete()


@pytest.mark.django_db
def test_oauth_attempt_creation_and_lifecycle(login_provider: LoginProvider) -> None:
    """Verify OAuthAttempt creation, expiry, validation, and lifecycle."""
    now = datetime.now(tz=UTC)
    expires = now + timedelta(minutes=10)
    attempt = OAuthAttempt.objects.create(
        provider=login_provider,
        state_hash="a" * 64,
        code_verifier="b" * 128,
        session_binding="c" * 64,
        next_path="/c/some-context/",
        expires_at=expires,
    )

    assert not attempt.is_consumed
    assert not attempt.is_expired
    assert attempt.is_valid
    assert f"OAuth attempt for {login_provider.name}" in str(attempt)

    with transaction.atomic():
        with pytest.raises(IntegrityError):
            OAuthAttempt.objects.create(
                provider=login_provider,
                state_hash="a" * 64,
                code_verifier="x" * 128,
                session_binding="y" * 64,
                expires_at=expires,
            )

    attempt.consumed_at = datetime.now(tz=UTC)
    attempt.save(update_fields=["consumed_at"])
    assert attempt.is_consumed
    assert not attempt.is_valid

    # Expired attempt
    expired_attempt = OAuthAttempt.objects.create(
        provider=login_provider,
        state_hash="e" * 64,
        code_verifier="f" * 128,
        session_binding="g" * 64,
        expires_at=now - timedelta(seconds=1),
    )
    assert expired_attempt.is_expired
    assert not expired_attempt.is_valid


@pytest.mark.django_db
def test_pending_launch_and_lti_registration_linkage(
    login_provider: LoginProvider,
    lti_registration: LTIRegistration,
    lti_deployment: LTIDeployment,
) -> None:
    """Verify PendingLaunch relationships, 512-char resource_link_id, and constraints."""
    assert lti_registration.login_provider == login_provider
    assert login_provider.lti_registrations.filter(id=lti_registration.id).exists()

    with pytest.raises(ProtectedError):
        login_provider.delete()

    now = datetime.now(tz=UTC)
    long_resource_link_id = "block-v1:Engage+ENG101+Demo+type@lti_consumer+block@" + ("x" * 400)
    assert len(long_resource_link_id) > 255

    pending = PendingLaunch.objects.create(
        token_hash="t" * 64,
        correlation_hash="c" * 64,
        registration=lti_registration,
        deployment=lti_deployment,
        subject="subject-platform-uuid-1",
        resource_link_id=long_resource_link_id,
        recognized_roles=["Instructor", "Learner"],
        display_name="Jane Doe",
        email="jane@example.edu",
        document_target="window",
        expires_at=now + timedelta(minutes=5),
    )

    assert not pending.is_consumed
    assert not pending.is_expired
    assert pending.is_valid
    assert f"Pending launch for {lti_registration}" in str(pending)

    with transaction.atomic():
        with pytest.raises(IntegrityError):
            PendingLaunch.objects.create(
                token_hash="t" * 64,
                correlation_hash="different-corr",
                registration=lti_registration,
                deployment=lti_deployment,
                subject="subject-2",
                resource_link_id="rl-200",
                expires_at=now + timedelta(minutes=5),
            )

    # Link OAuthAttempt to PendingLaunch
    attempt = OAuthAttempt.objects.create(
        provider=login_provider,
        state_hash="s" * 64,
        code_verifier="v" * 128,
        session_binding="b" * 64,
        pending_launch=pending,
        expires_at=now + timedelta(minutes=10),
    )
    assert attempt.pending_launch == pending
    attempt.clean()

    # Provider mismatch between OAuthAttempt and PendingLaunch.registration raises ValidationError
    other_provider = LoginProvider.objects.create(
        kind="openedx",
        name="Other LMS",
        base_url="https://other.example.edu",
        client_id="other-id",
        client_secret_env="OTHER_SECRET",
    )
    attempt.provider = other_provider
    with pytest.raises(ValidationError):
        attempt.clean()

    attempt.provider = login_provider
    attempt.save(update_fields=["provider"])

    # Deleting pending launch cascades to OAuthAttempt
    pending.delete()
    assert not OAuthAttempt.objects.filter(id=attempt.id).exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("url", "accepted"),
    [
        ("http://lms:8000", True),
        ("http://lms:8000/", True),
        ("https://lms.internal.example", True),
        ("", True),
        ("http://user:pass@lms:8000", False),
        ("http://lms.:8000", False),
        ("http://lms:8000/?a=b", False),
        ("lms:8000", False),
    ],
)
def test_admin_saves_a_provider_with_a_container_name_as_internal_url(
    admin_client: Client, login_provider: LoginProvider, url: str, accepted: bool
) -> None:
    """Tutor sets http://lms:8000 itself, so staff must be able to save that provider."""
    data = {key: value for key, value in model_to_dict(login_provider).items() if value is not None}
    response = admin_client.post(
        reverse("admin:identity_loginprovider_change", args=[login_provider.pk]),
        {**data, "internal_base_url": url},
    )
    login_provider.refresh_from_db()
    if accepted:
        assert response.status_code == 302, response.context["adminform"].form.errors
        assert login_provider.internal_base_url == url.rstrip("/")
    else:
        assert list(response.context["adminform"].form.errors) == ["internal_base_url"]
        assert login_provider.internal_base_url == ""


@pytest.mark.django_db
def test_admin_changelist_and_views(admin_client: Client, login_provider: LoginProvider) -> None:
    """Verify Django admin changelists, search, and add permission blocks."""
    res_provider = admin_client.get(reverse("admin:identity_loginprovider_changelist"))
    assert res_provider.status_code == 200

    res_account = admin_client.get(reverse("admin:identity_provideraccount_changelist"))
    assert res_account.status_code == 200

    res_pending = admin_client.get(reverse("admin:lti_pendinglaunch_changelist"))
    assert res_pending.status_code == 200

    # Add permissions are disabled for ProviderAccount and PendingLaunch
    res_account_add = admin_client.get(reverse("admin:identity_provideraccount_add"))
    assert res_account_add.status_code == 403

    res_pending_add = admin_client.get(reverse("admin:lti_pendinglaunch_add"))
    assert res_pending_add.status_code == 403
