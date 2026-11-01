"""Tests for operations commands: engage_doctor and engage_purge_expired."""

from __future__ import annotations

import io
import urllib.error
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.utils import timezone

from engage.accounts.models import User
from engage.events.models import CheckInAttempt, Event
from engage.identity.models import LoginProvider, OAuthAttempt
from engage.lti.models import LTIDeployment, LTIRegistration, OIDCLoginAttempt, PendingLaunch
from engage.organizations.models import Organization


@pytest.fixture
def test_user(db: Any) -> User:
    """Fixture providing a test user."""
    return User.objects.create_user(email="doctor-test@example.edu")


@pytest.fixture
def test_organization(test_user: User) -> Organization:
    """Fixture providing a test organization."""
    return Organization.objects.create(
        slug="ops-org",
        name="Ops Organization",
        created_by=test_user,
    )


@pytest.fixture
def test_event(test_user: User, test_organization: Organization) -> Event:
    """Fixture providing a test event."""
    start = timezone.now() + timedelta(days=1)
    return Event.objects.create(
        organization=test_organization,
        creator=test_user,
        title="Ops Test Event",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
    )


@pytest.fixture
def test_lti_registration(db: Any) -> LTIRegistration:
    """Fixture providing a test LTI registration."""
    return LTIRegistration.objects.create(
        issuer="https://platform.example.edu",
        client_id="client-ops-1",
        auth_login_url="https://platform.example.edu/login",
        auth_token_url="https://platform.example.edu/token",
        platform_jwks_url="https://platform.example.edu/jwks",
    )


@pytest.fixture
def test_lti_deployment(test_lti_registration: LTIRegistration) -> LTIDeployment:
    """Fixture providing a test LTI deployment."""
    return LTIDeployment.objects.create(
        registration=test_lti_registration,
        deployment_id="dep-ops-1",
    )


@pytest.fixture
def test_login_provider(db: Any) -> LoginProvider:
    """Fixture providing an enabled test login provider."""
    return LoginProvider.objects.create(
        kind="openedx",
        name="Test Open edX",
        base_url="https://lms.example.edu",
        client_id="test-client-id",
        client_secret_env="TEST_LOGIN_PROVIDER_SECRET",
        enabled=True,
    )


# --- engage_doctor tests ---


@pytest.mark.django_db
def test_doctor_clean_skip_network_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test doctor runs clean and reports OK under standard secure settings."""
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(
        settings, "SECRET_KEY", "a-very-long-and-secure-random-secret-key-123456789"
    )
    monkeypatch.setattr(
        settings, "SECURE_PROXY_SSL_HEADER", ("HTTP_X_FORWARDED_PROTO", "https")
    )

    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    output = out.getvalue()
    assert "[OK]   SECRET_KEY is configured securely." in output
    assert "Doctor diagnostics complete:" in output
    assert "0 failures." in output


@pytest.mark.django_db
def test_doctor_unapplied_migrations_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test doctor exits with code 1 if unapplied migrations exist."""
    mock_migration = MagicMock()
    mock_migration.app_label = "test_app"
    mock_migration.name = "0002_migration"
    plan = [(mock_migration, False)]

    monkeypatch.setattr(
        "django.db.migrations.executor.MigrationExecutor.migration_plan",
        lambda self, targets: plan,
    )

    out = io.StringIO()
    with pytest.raises(SystemExit) as exc_info:
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert exc_info.value.code == 1
    assert (
        "[FAIL] Unapplied database migrations detected (1): test_app.0002_migration"
        in out.getvalue()
    )


@pytest.mark.django_db
def test_doctor_postgres_superuser_warns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test doctor issues warning if PostgreSQL user is superuser."""
    monkeypatch.setattr(connection, "vendor", "postgresql")
    monkeypatch.setattr(
        "engage.accounts.management.commands.engage_doctor.Command._is_postgres_superuser",
        lambda self: True,
    )

    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    output = out.getvalue()
    assert "[WARN] Database connected as superuser" in output


@pytest.mark.django_db
def test_doctor_missing_secret_env_fails(
    test_login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test doctor exits with code 1 if a provider's secret env var is not set."""
    monkeypatch.delenv(test_login_provider.client_secret_env, raising=False)

    out = io.StringIO()
    with pytest.raises(SystemExit) as exc_info:
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert exc_info.value.code == 1
    output = out.getvalue()
    assert "[FAIL] LoginProvider 'Test Open edX'" in output
    assert "missing or empty environment secret 'TEST_LOGIN_PROVIDER_SECRET'" in output


@pytest.mark.django_db
def test_doctor_unreachable_network_endpoint_warns(
    test_login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test doctor issues warning if a network endpoint cannot be reached."""
    monkeypatch.setenv(test_login_provider.client_secret_env, "dummy-secret-value")

    def mock_urlopen(*args: Any, **kwargs: Any) -> Any:
        raise urllib.error.URLError("Connection refused")

    monkeypatch.setattr("urllib.request.urlopen", mock_urlopen)

    out = io.StringIO()
    call_command("engage_doctor", no_color=True, stdout=out)
    output = out.getvalue()
    assert "[WARN] LoginProvider 'Test Open edX' endpoint unreachable" in output


@pytest.mark.django_db
def test_doctor_strict_exits_on_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test --strict flag causes command to exit with code 1 on warnings."""
    monkeypatch.setattr(settings, "SECURE_PROXY_SSL_HEADER", None)

    out = io.StringIO()
    with pytest.raises(SystemExit) as exc_info:
        call_command(
            "engage_doctor", skip_network=True, strict=True, no_color=True, stdout=out
        )
    assert exc_info.value.code == 1
    assert "[WARN] SECURE_PROXY_SSL_HEADER is None" in out.getvalue()


@pytest.mark.django_db
def test_doctor_proxy_warning_when_trust_proxy_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test warning emitted when SECURE_PROXY_SSL_HEADER is not configured."""
    monkeypatch.setattr(settings, "SECURE_PROXY_SSL_HEADER", None)
    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "[WARN] SECURE_PROXY_SSL_HEADER is None" in out.getvalue()

    monkeypatch.setattr(
        settings, "SECURE_PROXY_SSL_HEADER", ("HTTP_X_FORWARDED_PROTO", "https")
    )
    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "[OK]   SECURE_PROXY_SSL_HEADER is configured." in out.getvalue()


@pytest.mark.django_db
def test_doctor_secret_key_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test SECRET_KEY checks across DEBUG=True and DEBUG=False."""
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "SECRET_KEY", "CHANGE_ME")
    out = io.StringIO()
    with pytest.raises(SystemExit) as exc_info:
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert exc_info.value.code == 1
    assert "[FAIL] SECRET_KEY is insecure or unset while DEBUG=False" in out.getvalue()

    monkeypatch.setattr(settings, "DEBUG", True)
    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "[WARN] SECRET_KEY uses an insecure dev key with DEBUG=True" in out.getvalue()


# --- engage_purge_expired tests ---


@pytest.mark.django_db
def test_purge_expired_all_models(
    test_user: User,
    test_event: Event,
    test_login_provider: LoginProvider,
    test_lti_registration: LTIRegistration,
    test_lti_deployment: LTIDeployment,
) -> None:
    """Test purging expired and consumed records across all 4 target models."""
    now = timezone.now()
    past = now - timedelta(days=2)
    future = now + timedelta(days=2)

    # 1. PendingLaunch
    p_expired = PendingLaunch.objects.create(
        token_hash="token-expired",
        correlation_hash="corr-expired",
        registration=test_lti_registration,
        deployment=test_lti_deployment,
        subject="sub1",
        resource_link_id="res1",
        expires_at=past,
    )
    p_consumed = PendingLaunch.objects.create(
        token_hash="token-consumed",
        correlation_hash="corr-consumed",
        registration=test_lti_registration,
        deployment=test_lti_deployment,
        subject="sub2",
        resource_link_id="res2",
        expires_at=future,
        consumed_at=now,
    )
    p_active = PendingLaunch.objects.create(
        token_hash="token-active",
        correlation_hash="corr-active",
        registration=test_lti_registration,
        deployment=test_lti_deployment,
        subject="sub3",
        resource_link_id="res3",
        expires_at=future,
    )

    # 2. OIDCLoginAttempt
    o_expired = OIDCLoginAttempt.objects.create(
        registration=test_lti_registration,
        state_hash="state-exp",
        nonce_hash="nonce-exp",
        browser_binding_hash="bind-exp",
        expected_target="https://target.com",
        expires_at=past,
    )
    o_consumed = OIDCLoginAttempt.objects.create(
        registration=test_lti_registration,
        state_hash="state-con",
        nonce_hash="nonce-con",
        browser_binding_hash="bind-con",
        expected_target="https://target.com",
        expires_at=future,
        consumed_at=now,
    )
    o_active = OIDCLoginAttempt.objects.create(
        registration=test_lti_registration,
        state_hash="state-act",
        nonce_hash="nonce-act",
        browser_binding_hash="bind-act",
        expected_target="https://target.com",
        expires_at=future,
    )

    # 3. OAuthAttempt
    oa_expired = OAuthAttempt.objects.create(
        provider=test_login_provider,
        state_hash="oa-exp",
        code_verifier="ver-exp",
        session_binding="bind-exp",
        expires_at=past,
    )
    oa_consumed = OAuthAttempt.objects.create(
        provider=test_login_provider,
        state_hash="oa-con",
        code_verifier="ver-con",
        session_binding="bind-con",
        expires_at=future,
        consumed_at=now,
    )
    oa_active = OAuthAttempt.objects.create(
        provider=test_login_provider,
        state_hash="oa-act",
        code_verifier="ver-act",
        session_binding="bind-act",
        expires_at=future,
    )

    # 4. CheckInAttempt
    user2 = User.objects.create_user(email="user2@example.edu")
    user3 = User.objects.create_user(email="user3@example.edu")
    user4 = User.objects.create_user(email="user4@example.edu")

    # c_old_window: window_start <= now - 24h -> purge
    c_old_window = CheckInAttempt.objects.create(
        event=test_event,
        user=test_user,
        failed_count=2,
        window_start=now - timedelta(hours=25),
    )
    # c_recent_window: window_start = now - 1h -> keep
    c_recent_window = CheckInAttempt.objects.create(
        event=test_event,
        user=user2,
        failed_count=1,
        window_start=now - timedelta(hours=1),
    )

    # Past event: ends_at <= now
    past_event = Event.objects.create(
        organization=test_event.organization,
        creator=test_user,
        title="Past Event",
        starts_at=datetime(2020, 1, 1, 10, tzinfo=UTC),
        ends_at=datetime(2020, 1, 1, 12, tzinfo=UTC),
    )
    # c_null_window_past_event: window_start is None and event__ends_at <= now -> purge
    c_null_window_past_event = CheckInAttempt.objects.create(
        event=past_event,
        user=user3,
        failed_count=3,
        window_start=None,
    )
    # c_null_window_future_event: window_start is None and event__ends_at > now -> keep
    c_null_window_future_event = CheckInAttempt.objects.create(
        event=test_event,
        user=user4,
        failed_count=1,
        window_start=None,
    )

    out = io.StringIO()
    call_command("engage_purge_expired", stdout=out)
    output = out.getvalue()

    assert "PendingLaunch: 2 row(s) purged." in output
    assert "OIDCLoginAttempt: 2 row(s) purged." in output
    assert "OAuthAttempt: 2 row(s) purged." in output
    assert "CheckInAttempt: 2 row(s) purged." in output
    assert "Total: 8 row(s) purged." in output

    # Verify preserved records
    assert PendingLaunch.objects.filter(pk=p_active.pk).exists()
    assert OIDCLoginAttempt.objects.filter(pk=o_active.pk).exists()
    assert OAuthAttempt.objects.filter(pk=oa_active.pk).exists()
    assert CheckInAttempt.objects.filter(pk=c_recent_window.pk).exists()
    assert CheckInAttempt.objects.filter(pk=c_null_window_future_event.pk).exists()

    # Verify purged records are deleted
    assert not PendingLaunch.objects.filter(pk__in=[p_expired.pk, p_consumed.pk]).exists()
    assert not OIDCLoginAttempt.objects.filter(pk__in=[o_expired.pk, o_consumed.pk]).exists()
    assert not OAuthAttempt.objects.filter(pk__in=[oa_expired.pk, oa_consumed.pk]).exists()
    assert not CheckInAttempt.objects.filter(
        pk__in=[c_old_window.pk, c_null_window_past_event.pk]
    ).exists()


@pytest.mark.django_db
def test_purge_expired_dry_run(
    test_user: User,
    test_lti_registration: LTIRegistration,
    test_lti_deployment: LTIDeployment,
) -> None:
    """Test --dry-run option reports eligible rows without deleting them."""
    now = timezone.now()
    p_expired = PendingLaunch.objects.create(
        token_hash="token-dry-exp",
        correlation_hash="corr-dry-exp",
        registration=test_lti_registration,
        deployment=test_lti_deployment,
        subject="sub1",
        resource_link_id="res1",
        expires_at=now - timedelta(days=1),
    )

    out = io.StringIO()
    call_command("engage_purge_expired", dry_run=True, stdout=out)
    output = out.getvalue()

    assert "[DRY-RUN] PendingLaunch: 1 row(s) would be purged." in output
    assert "[DRY-RUN] Total: 1 row(s) would be purged." in output

    # Record must still exist after dry-run
    assert PendingLaunch.objects.filter(pk=p_expired.pk).exists()
