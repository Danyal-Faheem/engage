"""Tests for operations commands: engage_doctor and engage_purge_expired."""

from __future__ import annotations

import contextlib
import http.server
import io
import threading
import urllib.error
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection
from django.db.backends.base.base import BaseDatabaseWrapper
from django.test import Client, override_settings
from django.utils import timezone

from engage.accounts.models import User
from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    CourseGroupMembership,
    Enrollment,
    ExternalUser,
    SyncJob,
)
from engage.events.models import CheckInAttempt, Event
from engage.identity.models import LoginProvider, OAuthAttempt
from engage.lti.models import (
    DeepLinkSession,
    LaunchGrant,
    LTIDeployment,
    LTIRegistration,
    OIDCLoginAttempt,
    PendingLaunch,
)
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
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_clean_skip_network_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test doctor runs clean and reports OK under standard secure settings."""
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(
        settings, "SECRET_KEY", "a-very-long-and-secure-random-secret-key-123456789"
    )
    monkeypatch.setattr(settings, "SECURE_PROXY_SSL_HEADER", ("HTTP_X_FORWARDED_PROTO", "https"))

    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    output = out.getvalue()
    assert "[OK]   SECRET_KEY is configured securely." in output
    assert "Doctor diagnostics complete:" in output
    assert "0 failures." in output


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_accepts_canvas_login_provider_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    """Canvas LoginProvider registrations resolve in the operational adapter check."""
    monkeypatch.setenv("CANVAS_DOCTOR_SECRET", "canvas-secret")
    LoginProvider.objects.create(
        kind="canvas",
        name="Campus Canvas",
        base_url="https://school.instructure.com",
        client_id="canvas-doctor-client",
        client_secret_env="CANVAS_DOCTOR_SECRET",
    )
    out = io.StringIO()

    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)

    assert "unsupported login provider kind" not in out.getvalue()
    assert "Doctor diagnostics complete:" in out.getvalue()


@pytest.mark.django_db
def test_doctor_fails_without_active_tool_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without an active LTI tool key the JWKS is empty and Deep Linking cannot sign."""
    monkeypatch.setattr(settings, "ENGAGE_PUBLIC_BASE_URL", "https://engage.example.edu")
    out = io.StringIO()
    with pytest.raises(CommandError) as exc_info:
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "Doctor diagnostics found 1 failure(s)." in str(exc_info.value)
    assert "[FAIL] No active LTI tool key" in out.getvalue()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
@pytest.mark.parametrize(
    ("base_url", "debug", "expected_line"),
    [
        ("", False, "[FAIL] ENGAGE_PUBLIC_BASE_URL is not set"),
        ("http://testserver", False, "[FAIL] ENGAGE_PUBLIC_BASE_URL is the placeholder"),
        ("http://testserver", True, "[FAIL] ENGAGE_PUBLIC_BASE_URL is the placeholder"),
        ("http://engage.example.edu", False, "[WARN] ENGAGE_PUBLIC_BASE_URL uses http://"),
        ("HTTP://engage.example.edu", False, "[WARN] ENGAGE_PUBLIC_BASE_URL uses http://"),
        ("https://engage.example.edu", False, "[OK]   ENGAGE_PUBLIC_BASE_URL is set"),
        ("http://engage.example.edu", True, "[OK]   ENGAGE_PUBLIC_BASE_URL is set"),
        ("HTTP://engage.example.edu", True, "[OK]   ENGAGE_PUBLIC_BASE_URL is set"),
    ],
)
def test_doctor_checks_the_public_base_url(
    monkeypatch: pytest.MonkeyPatch, base_url: str, debug: bool, expected_line: str
) -> None:
    """The public base URL must be real: unset or the placeholder fails; http warns off DEBUG."""
    monkeypatch.setattr(settings, "ENGAGE_PUBLIC_BASE_URL", base_url)
    monkeypatch.setattr(settings, "DEBUG", debug)
    out = io.StringIO()
    with contextlib.suppress(CommandError):
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert expected_line in out.getvalue()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
@pytest.mark.parametrize(
    ("campus_zone", "event_zones", "warned_zone"),
    [
        ("", ["UTC", "Asia/Dubai", "Asia/Dubai"], "Asia/Dubai"),
        ("", ["Asia/Dubai", "America/New_York"], "America/New_York"),
        ("", ["UTC", "UTC", "Asia/Dubai"], None),
        ("", ["Etc/UTC"], None),
        ("", [], None),
        # Set to UTC on purpose.
        ("UTC", ["Asia/Dubai"], None),
        ("Asia/Dubai", ["America/New_York"], None),
    ],
)
def test_doctor_reports_the_campus_time_zone_and_warns_when_it_is_not_set(
    settings: Any,
    test_event: Event,
    campus_zone: str,
    event_zones: list[str],
    warned_zone: str | None,
) -> None:
    """The warning names the most common event time zone, first by name when two are level."""
    settings.ENGAGE_TIME_ZONE = campus_zone
    fields = {
        "organization": test_event.organization,
        "creator": test_event.creator,
        "starts_at": test_event.starts_at,
        "ends_at": test_event.ends_at,
    }
    test_event.delete()
    Event.objects.bulk_create(
        [Event(title=f"Event {n}", timezone=z, **fields) for n, z in enumerate(event_zones)]
    )
    out = io.StringIO()

    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)

    output = out.getvalue()
    if campus_zone:
        assert f"[INFO] The campus time zone is {campus_zone}." in output
    else:
        assert "[INFO] ENGAGE_TIME_ZONE is not set, so the campus time zone is UTC." in output
    warning = "[WARN] The most common event time zone is"
    assert (warning in output) is (warned_zone is not None)
    if warned_zone is not None:
        assert f"{warning} {warned_zone}, but ENGAGE_TIME_ZONE is not set." in output


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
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
    with pytest.raises(CommandError) as exc_info:
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "Doctor diagnostics found 1 failure(s)." in str(exc_info.value)
    assert (
        "[FAIL] Unapplied database migrations detected (1): test_app.0002_migration"
        in out.getvalue()
    )


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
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
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_missing_secret_env_fails(
    test_login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test doctor exits with code 1 if a provider's secret env var is not set."""
    monkeypatch.delenv(test_login_provider.client_secret_env, raising=False)

    out = io.StringIO()
    with pytest.raises(CommandError) as exc_info:
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "Doctor diagnostics found 1 failure(s)." in str(exc_info.value)
    output = out.getvalue()
    assert "[FAIL] LoginProvider 'Test Open edX'" in output
    assert "missing or empty environment secret 'TEST_LOGIN_PROVIDER_SECRET'" in output


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_unreachable_network_endpoint_warns(
    test_login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test doctor issues warning if a network endpoint cannot be reached."""
    monkeypatch.setenv(test_login_provider.client_secret_env, "dummy-secret-value")

    def mock_open(*args: Any, **kwargs: Any) -> Any:
        raise urllib.error.URLError("Connection refused")

    monkeypatch.setattr("urllib.request.OpenerDirector.open", mock_open)

    out = io.StringIO()
    call_command("engage_doctor", no_color=True, stdout=out)
    output = out.getvalue()
    assert "[WARN] LoginProvider 'Test Open edX' endpoint unreachable" in output


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_strict_exits_on_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test --strict flag causes command to exit with code 1 on warnings."""
    monkeypatch.setattr(settings, "SECURE_PROXY_SSL_HEADER", None)

    out = io.StringIO()
    with pytest.raises(SystemExit) as exc_info:
        call_command("engage_doctor", skip_network=True, strict=True, no_color=True, stdout=out)
    assert exc_info.value.code == 1
    assert "[WARN] SECURE_PROXY_SSL_HEADER is None" in out.getvalue()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_proxy_warning_when_trust_proxy_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test warning emitted when SECURE_PROXY_SSL_HEADER is not configured."""
    monkeypatch.setattr(settings, "SECURE_PROXY_SSL_HEADER", None)
    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "[WARN] SECURE_PROXY_SSL_HEADER is None" in out.getvalue()

    monkeypatch.setattr(settings, "SECURE_PROXY_SSL_HEADER", ("HTTP_X_FORWARDED_PROTO", "https"))
    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "[OK]   SECURE_PROXY_SSL_HEADER is configured." in out.getvalue()


@pytest.mark.parametrize(
    ("debug", "base_url", "expect_warning"),
    [
        pytest.param(True, "http://engage.example.edu", False, id="debug-plain-http"),
        pytest.param(
            True, "HTTP://engage.example.edu", False, id="debug-plain-http-uppercase-scheme"
        ),
        pytest.param(False, "http://engage.example.edu", True, id="production-plain-http"),
        pytest.param(True, "https://engage.example.edu", True, id="debug-behind-tls"),
        pytest.param(False, "https://engage.example.edu", True, id="production-behind-tls"),
    ],
)
def test_doctor_proxy_warning_skips_only_debug_plain_http(
    monkeypatch: pytest.MonkeyPatch, debug: bool, base_url: str, expect_warning: bool
) -> None:
    """The proxy header matters only behind a TLS proxy.

    A DEBUG install on plain http has no proxy in front (the dev stack publishes the runserver
    port directly), so a missing header is expected there. Every other install still warns.
    """
    from engage.accounts.management.commands.engage_doctor import Command

    monkeypatch.setattr(settings, "DEBUG", debug)
    monkeypatch.setattr(settings, "ENGAGE_PUBLIC_BASE_URL", base_url)
    monkeypatch.setattr(settings, "SECURE_PROXY_SSL_HEADER", None)
    out = io.StringIO()
    command = Command(stdout=out, no_color=True)

    command.check_proxy_ssl()

    if expect_warning:
        assert command.warn_count == 1
        assert "[WARN] SECURE_PROXY_SSL_HEADER is None" in out.getvalue()
    else:
        assert command.warn_count == 0
        assert command.ok_count == 1
        assert "SECURE_PROXY_SSL_HEADER is unset" in out.getvalue()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_secret_key_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test SECRET_KEY checks across DEBUG=True and DEBUG=False."""
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "SECRET_KEY", "CHANGE_ME")
    out = io.StringIO()
    with pytest.raises(CommandError) as exc_info:
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "Doctor diagnostics found 1 failure(s)." in str(exc_info.value)
    assert "[FAIL] SECRET_KEY is insecure or unset while DEBUG=False" in out.getvalue()

    monkeypatch.setattr(settings, "DEBUG", True)
    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "[WARN] SECRET_KEY uses an insecure dev key with DEBUG=True" in out.getvalue()

    # Secret key shorter than 32 characters in production warns and fails strict mode
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "SECRET_KEY", "short-key-under-32-chars")
    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "[WARN] SECRET_KEY is shorter than 32 characters" in out.getvalue()

    out_strict = io.StringIO()
    with pytest.raises(SystemExit) as exc_info:
        call_command(
            "engage_doctor", skip_network=True, strict=True, no_color=True, stdout=out_strict
        )
    assert exc_info.value.code == 1
    assert "[WARN] SECRET_KEY is shorter than 32 characters" in out_strict.getvalue()


@pytest.mark.django_db
@pytest.mark.parametrize("status_code", [404, 500])
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_network_probe_http_error_warns(
    test_login_provider: LoginProvider,
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    """Test doctor records warning when provider probe returns 404 or 500."""
    monkeypatch.setenv(test_login_provider.client_secret_env, "dummy-secret-value")

    def mock_open(*args: Any, **kwargs: Any) -> Any:
        raise urllib.error.HTTPError(
            url=test_login_provider.base_url,
            code=status_code,
            msg=f"HTTP Error {status_code}",
            hdrs=MagicMock(),
            fp=None,
        )

    monkeypatch.setattr("urllib.request.OpenerDirector.open", mock_open)

    out = io.StringIO()
    call_command("engage_doctor", no_color=True, stdout=out)
    output = out.getvalue()
    assert f"[WARN] LoginProvider 'Test Open edX' endpoint returned HTTP {status_code}" in output


@pytest.mark.django_db
@pytest.mark.parametrize("status_code", [200, 401, 403, 405])
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_network_probe_provider_allowed_status_passes(
    test_login_provider: LoginProvider,
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    """Test doctor records OK when provider endpoint returns 200, 401, 403, or 405."""
    monkeypatch.setenv(test_login_provider.client_secret_env, "dummy-secret-value")

    if status_code == 200:
        mock_resp = MagicMock()
        mock_resp.getcode.return_value = 200
        mock_resp.status = 200
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = None
        monkeypatch.setattr("urllib.request.OpenerDirector.open", lambda *a, **kw: mock_resp)
    else:

        def mock_open(*args: Any, **kwargs: Any) -> Any:
            raise urllib.error.HTTPError(
                url=test_login_provider.base_url,
                code=status_code,
                msg=f"HTTP Error {status_code}",
                hdrs=MagicMock(),
                fp=None,
            )

        monkeypatch.setattr("urllib.request.OpenerDirector.open", mock_open)

    out = io.StringIO()
    call_command("engage_doctor", no_color=True, stdout=out)
    output = out.getvalue()
    assert "[OK]   LoginProvider 'Test Open edX' endpoint reachable" in output
    assert f"[status {status_code}]" in output


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_login_provider_probes_internal_base_url_when_set(
    test_login_provider: LoginProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test doctor reachability probe targets internal_base_url if configured."""
    monkeypatch.setenv(test_login_provider.client_secret_env, "dummy-secret-value")
    test_login_provider.internal_base_url = "http://lms.internal:8000"
    test_login_provider.save()

    probed_urls: list[str] = []

    def mock_open(self: Any, req: Any, *args: Any, **kwargs: Any) -> Any:
        url = req.full_url if hasattr(req, "full_url") else str(req)
        probed_urls.append(url)
        mock_resp = MagicMock()
        mock_resp.getcode.return_value = 200
        mock_resp.status = 200
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = None
        return mock_resp

    monkeypatch.setattr("urllib.request.OpenerDirector.open", mock_open)

    out = io.StringIO()
    call_command("engage_doctor", no_color=True, stdout=out)
    assert "http://lms.internal:8000" in probed_urls
    assert test_login_provider.base_url not in probed_urls


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_lti_jwks_probe_success(
    test_lti_registration: LTIRegistration,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test LTIRegistration JWKS probe logs OK on HTTP 200."""
    mock_resp = MagicMock()
    mock_resp.getcode.return_value = 200
    mock_resp.status = 200
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = None
    monkeypatch.setattr("urllib.request.OpenerDirector.open", lambda *a, **kw: mock_resp)

    out = io.StringIO()
    call_command("engage_doctor", no_color=True, stdout=out)
    output = out.getvalue()
    assert f"[OK]   LTIRegistration '{test_lti_registration}' JWKS endpoint reachable" in output


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_lti_jwks_probe_404_warns(
    test_lti_registration: LTIRegistration,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test LTIRegistration JWKS probe logs warning on HTTP 404."""

    def mock_open(*args: Any, **kwargs: Any) -> Any:
        raise urllib.error.HTTPError(
            url=test_lti_registration.platform_jwks_url,
            code=404,
            msg="Not Found",
            hdrs=MagicMock(),
            fp=None,
        )

    monkeypatch.setattr("urllib.request.OpenerDirector.open", mock_open)

    out = io.StringIO()
    call_command("engage_doctor", no_color=True, stdout=out)
    output = out.getvalue()
    assert (
        f"[WARN] LTIRegistration '{test_lti_registration}' JWKS endpoint returned HTTP 404"
        in output
    )


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_staticfiles_check_debug_false(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test staticfiles check verifies STATIC_ROOT and staticfiles.json when DEBUG=False."""
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "SECRET_KEY", "a-secure-secret-key-for-static-testing-12345")
    monkeypatch.setattr(settings, "SECURE_PROXY_SSL_HEADER", ("HTTP_X_FORWARDED_PROTO", "https"))

    non_existent = tmp_path / "does_not_exist"
    monkeypatch.setattr(settings, "STATIC_ROOT", non_existent)

    out = io.StringIO()
    with pytest.raises(CommandError) as exc_info:
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "Doctor diagnostics found 1 failure(s)." in str(exc_info.value)
    assert "[FAIL] STATIC_ROOT directory does not exist" in out.getvalue()

    static_dir = tmp_path / "static_dir"
    static_dir.mkdir()
    monkeypatch.setattr(settings, "STATIC_ROOT", static_dir)

    out = io.StringIO()
    with pytest.raises(CommandError) as exc_info:
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "Doctor diagnostics found 1 failure(s)." in str(exc_info.value)
    assert "Staticfiles manifest missing at" in out.getvalue()

    manifest_file = static_dir / "staticfiles.json"
    manifest_file.write_text('{"paths": {}, "version": "1.0"}')

    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "[OK]   Static files manifest found at" in out.getvalue()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_warns_when_no_providers_or_lti(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test doctor emits a warning if no enabled LoginProvider and LTIRegistration exist."""
    LoginProvider.objects.all().delete()
    LTIRegistration.objects.all().delete()

    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    output = out.getvalue()
    assert "[WARN] No enabled login providers or LTI tools are configured." in output


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_connector_same_client_id_warns(
    test_login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test doctor emits warning when connector reuses same client_id as its LoginProvider."""
    monkeypatch.setenv(test_login_provider.client_secret_env, "secret-login")
    monkeypatch.setenv("TEST_CONNECTOR_SECRET", "secret-conn")

    connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Shared Credential Connector",
        login_provider=test_login_provider,
        base_url="https://lms.example.edu",
        client_id=test_login_provider.client_id,
        client_secret_env="TEST_CONNECTOR_SECRET",
        enabled=True,
    )

    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    output = out.getvalue()

    expected_warning = (
        f"Connector '{connector.name}' uses the same client_id as its "
        f"LoginProvider '{test_login_provider.name}'; "
        "use separate client credentials for connector and login."
    )
    assert f"[WARN] {expected_warning}" in output


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_connector_distinct_client_id_no_warning(
    test_login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test doctor does not emit warning when connector uses a distinct client_id."""
    monkeypatch.setenv(test_login_provider.client_secret_env, "secret-login")
    monkeypatch.setenv("TEST_CONNECTOR_SECRET", "secret-conn")

    Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Distinct Credential Connector",
        login_provider=test_login_provider,
        base_url="https://lms.example.edu",
        client_id="separate-client-id-999",
        client_secret_env="TEST_CONNECTOR_SECRET",
        enabled=True,
    )

    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    output = out.getvalue()

    assert "uses the same client_id as its LoginProvider" not in output


def _connector_doctor_output(
    provider: LoginProvider,
    monkeypatch: pytest.MonkeyPatch,
    *,
    skip_network: bool,
    env: dict[str, str] | None = None,
    **fields: Any,
) -> str:
    """Create one connector, run the doctor outside DEBUG and return its output."""
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setenv("TEST_CONNECTOR_SECRET", "secret-conn")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    provider.enabled = False  # so that the doctor does not probe the provider's address
    provider.save(update_fields=["enabled"])
    Connector.objects.create(
        name="Campus",
        login_provider=provider,
        client_id="connector-client",
        client_secret_env="TEST_CONNECTOR_SECRET",
        **fields,
    )
    out = io.StringIO()
    # Other checks may fail outside DEBUG. Only the connector lines matter here.
    with contextlib.suppress(CommandError):
        call_command("engage_doctor", skip_network=skip_network, no_color=True, stdout=out)
    return out.getvalue()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
@pytest.mark.parametrize("kind", ["openedx", "moodle", "canvas"])
def test_doctor_warns_about_a_private_lms_address(
    kind: str, test_login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A connector whose LMS address is private and has no internal URL gets one clear warning."""
    output = _connector_doctor_output(
        test_login_provider,
        monkeypatch,
        skip_network=False,
        kind=kind,
        base_url="https://127.0.0.1",
    )
    lines = [line for line in output.splitlines() if "The LMS address is private." in line]
    assert len(lines) == 1
    assert lines[0].startswith("[WARN] Connector 'Campus'")
    assert "Set the internal URL on this connector." in lines[0]


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
@pytest.mark.parametrize(
    ("kind", "base_url", "internal_base_url", "warns"),
    [
        ("openedx", "http://lms.example.edu", "", True),
        ("openedx", "http://lms.example.edu", "http://lms:8000", False),
        ("openedx", "https://lms.example.edu", "", False),
        ("moodle", "http://lms.example.edu", "", False),
    ],
)
def test_doctor_warns_when_the_connector_secret_is_unencrypted(
    kind: str,
    base_url: str,
    internal_base_url: str,
    warns: bool,
    test_login_provider: LoginProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plain http is a warning unless every request uses the internal URL, as with Tutor."""
    output = _connector_doctor_output(
        test_login_provider,
        monkeypatch,
        skip_network=True,
        kind=kind,
        base_url=base_url,
        internal_base_url=internal_base_url,
    )
    assert ("[WARN] Connector 'Campus': the base URL is plain http://" in output) is warns


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
@pytest.mark.parametrize(
    ("env", "warns"),
    [
        ({"HTTPS_PROXY": "http://user:proxy-pass@proxy.example.edu:3128"}, True),
        ({"all_proxy": "http://user:proxy-pass@proxy.example.edu:3128"}, True),
        ({"HTTP_PROXY": "http://user:proxy-pass@proxy.example.edu:3128"}, False),
        ({"HTTPS_PROXY": "http://proxy.example.edu:3128", "NO_PROXY": ".example.edu"}, False),
    ],
)
def test_doctor_warns_when_a_proxy_would_be_ignored(
    env: dict[str, str],
    warns: bool,
    test_login_provider: LoginProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A proxy that covers the LMS address is named as ignored, without its value."""
    output = _connector_doctor_output(
        test_login_provider,
        monkeypatch,
        skip_network=True,
        kind="openedx",
        base_url="https://lms.example.edu",
        env=env,
    )
    assert ("connectors ignore proxies and connect directly" in output) is warns
    assert "proxy-pass" not in output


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
        consumed_at=past,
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
        consumed_at=past,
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
        consumed_at=past,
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
    # c_null_window_past_event: event__ends_at <= now -> purge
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

    # 5. LaunchGrant
    lg_expired = LaunchGrant.objects.create(
        user=test_user,
        session_key="sess-exp",
        registration=test_lti_registration,
        deployment=test_lti_deployment,
        resource_link_id="res-lg-exp",
        expires_at=past,
    )
    lg_revoked = LaunchGrant.objects.create(
        user=test_user,
        session_key="sess-rev",
        registration=test_lti_registration,
        deployment=test_lti_deployment,
        resource_link_id="res-lg-rev",
        expires_at=future,
        revoked_at=past,
    )
    lg_active = LaunchGrant.objects.create(
        user=test_user,
        session_key="sess-act",
        registration=test_lti_registration,
        deployment=test_lti_deployment,
        resource_link_id="res-lg-act",
        expires_at=future,
    )
    lg_recently_revoked = LaunchGrant.objects.create(
        user=test_user,
        session_key="sess-recent-rev",
        registration=test_lti_registration,
        deployment=test_lti_deployment,
        resource_link_id="res-lg-recent",
        expires_at=future,
        revoked_at=now - timedelta(minutes=10),
    )

    out = io.StringIO()
    call_command("engage_purge_expired", stdout=out)
    output = out.getvalue()

    assert "PendingLaunch: 2 row(s) purged." in output
    assert "OIDCLoginAttempt: 2 row(s) purged." in output
    assert "OAuthAttempt: 2 row(s) purged." in output
    assert "CheckInAttempt: 2 row(s) purged." in output
    assert "LaunchGrant: 2 row(s) purged." in output
    assert "Total: 10 row(s) purged." in output

    # Verify preserved records
    assert PendingLaunch.objects.filter(pk=p_active.pk).exists()
    assert OIDCLoginAttempt.objects.filter(pk=o_active.pk).exists()
    assert OAuthAttempt.objects.filter(pk=oa_active.pk).exists()
    assert CheckInAttempt.objects.filter(pk=c_recent_window.pk).exists()
    assert CheckInAttempt.objects.filter(pk=c_null_window_future_event.pk).exists()
    assert LaunchGrant.objects.filter(pk=lg_active.pk).exists()
    assert LaunchGrant.objects.filter(pk=lg_recently_revoked.pk).exists()

    # Verify purged records are deleted
    assert not PendingLaunch.objects.filter(pk__in=[p_expired.pk, p_consumed.pk]).exists()
    assert not OIDCLoginAttempt.objects.filter(pk__in=[o_expired.pk, o_consumed.pk]).exists()
    assert not OAuthAttempt.objects.filter(pk__in=[oa_expired.pk, oa_consumed.pk]).exists()
    assert not CheckInAttempt.objects.filter(
        pk__in=[c_old_window.pk, c_null_window_past_event.pk]
    ).exists()
    assert not LaunchGrant.objects.filter(pk__in=[lg_expired.pk, lg_revoked.pk]).exists()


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


@pytest.mark.django_db
def test_purge_expired_preserves_pending_launch_with_active_oauth(
    test_lti_registration: LTIRegistration,
    test_lti_deployment: LTIDeployment,
    test_login_provider: LoginProvider,
) -> None:
    """Test PendingLaunch is not purged if an active OAuthAttempt is linked to it."""
    now = timezone.now()
    past = now - timedelta(days=2)
    future = now + timedelta(hours=1)

    pending_launch = PendingLaunch.objects.create(
        token_hash="pending-with-active-oauth",
        correlation_hash="corr-active-oauth",
        registration=test_lti_registration,
        deployment=test_lti_deployment,
        subject="sub-active",
        resource_link_id="res-active",
        expires_at=past,
        consumed_at=past,
    )

    active_oauth = OAuthAttempt.objects.create(
        provider=test_login_provider,
        state_hash="oauth-active-state",
        code_verifier="code-ver",
        session_binding="session-bind",
        pending_launch=pending_launch,
        expires_at=future,
        consumed_at=None,
    )

    out = io.StringIO()
    call_command("engage_purge_expired", stdout=out)
    output = out.getvalue()

    assert "PendingLaunch: 0 row(s) purged." in output
    assert PendingLaunch.objects.filter(pk=pending_launch.pk).exists()

    # Mark active OAuthAttempt as consumed and expired
    active_oauth.consumed_at = past
    active_oauth.expires_at = past
    active_oauth.save()

    out2 = io.StringIO()
    call_command("engage_purge_expired", stdout=out2)
    output2 = out2.getvalue()

    assert "PendingLaunch: 1 row(s) purged." in output2
    assert not PendingLaunch.objects.filter(pk=pending_launch.pk).exists()


@pytest.mark.django_db
def test_purge_expired_consumed_grace_period(
    test_user: User,
    test_lti_registration: LTIRegistration,
    test_lti_deployment: LTIDeployment,
    test_login_provider: LoginProvider,
) -> None:
    """Test consumed and recently revoked records within 1-hour grace period are preserved."""
    now = timezone.now()
    future = now + timedelta(hours=2)

    p_recent = PendingLaunch.objects.create(
        token_hash="p-recent-consumed",
        correlation_hash="corr-recent",
        registration=test_lti_registration,
        deployment=test_lti_deployment,
        subject="sub-recent",
        resource_link_id="res-recent",
        expires_at=future,
        consumed_at=now - timedelta(minutes=10),
    )
    o_recent = OIDCLoginAttempt.objects.create(
        registration=test_lti_registration,
        state_hash="o-recent-state",
        nonce_hash="nonce-recent",
        browser_binding_hash="bind-recent",
        expected_target="https://target.com",
        expires_at=future,
        consumed_at=now - timedelta(minutes=10),
    )
    oa_recent = OAuthAttempt.objects.create(
        provider=test_login_provider,
        state_hash="oa-recent-state",
        code_verifier="ver-recent",
        session_binding="bind-recent",
        expires_at=future,
        consumed_at=now - timedelta(minutes=10),
    )
    lg_recent = LaunchGrant.objects.create(
        user=test_user,
        session_key="sess-recent-rev",
        registration=test_lti_registration,
        deployment=test_lti_deployment,
        resource_link_id="res-lg-recent",
        expires_at=future,
        revoked_at=now - timedelta(minutes=10),
    )

    call_command("engage_purge_expired", stdout=io.StringIO())

    assert PendingLaunch.objects.filter(pk=p_recent.pk).exists()
    assert OIDCLoginAttempt.objects.filter(pk=o_recent.pk).exists()
    assert OAuthAttempt.objects.filter(pk=oa_recent.pk).exists()
    assert LaunchGrant.objects.filter(pk=lg_recent.pk).exists()


@pytest.mark.django_db
def test_purge_expired_checkin_concluded_event(
    test_user: User,
    test_organization: Organization,
) -> None:
    """Test CheckInAttempt for concluded event is purged even if window_start is recent."""
    now = timezone.now()
    concluded_event = Event.objects.create(
        organization=test_organization,
        creator=test_user,
        title="Concluded Event",
        starts_at=now - timedelta(hours=3),
        ends_at=now - timedelta(hours=1),
    )
    attempt = CheckInAttempt.objects.create(
        event=concluded_event,
        user=test_user,
        failed_count=1,
        window_start=now - timedelta(minutes=5),
    )

    out = io.StringIO()
    call_command("engage_purge_expired", stdout=out)
    output = out.getvalue()

    assert "CheckInAttempt: 1 row(s) purged." in output
    assert not CheckInAttempt.objects.filter(pk=attempt.pk).exists()


@pytest.mark.django_db
def test_purge_expired_connector_retention_rules(
    test_user: User,
    test_login_provider: LoginProvider,
    test_lti_registration: LTIRegistration,
    test_lti_deployment: LTIDeployment,
) -> None:
    """Test retention rules for Enrollment, ExternalUser, Course, DeepLinkSession, SyncJob."""
    now = timezone.now()
    past_stale = now - timedelta(days=35)
    past_recent = now - timedelta(days=10)

    connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Retention Test Connector",
        login_provider=test_login_provider,
        base_url="https://retention.example.edu",
        client_id="retention-client",
        client_secret_env="RETENTION_SECRET",
    )

    # 1. Course
    archived_space = Organization.objects.create(
        name="Archived Space", slug="archived-space", created_by=test_user
    )
    c_stale_archived = Course.objects.create(
        connector=connector,
        external_id="course-archived-stale",
        title="Stale Archived Course",
        status=Course.Status.ARCHIVED,
        space=archived_space,
    )
    Course.objects.filter(id=c_stale_archived.id).update(updated_at=past_stale)

    active_space = Organization.objects.create(
        name="Active Space", slug="active-space", created_by=test_user
    )
    c_recent_archived = Course.objects.create(
        connector=connector,
        external_id="course-archived-recent",
        title="Recent Archived Course",
        status=Course.Status.ARCHIVED,
        space=active_space,
    )
    Course.objects.filter(id=c_recent_archived.id).update(updated_at=past_recent)

    c_active = Course.objects.create(
        connector=connector,
        external_id="course-active",
        title="Active Course",
        status=Course.Status.ACTIVE,
    )

    # 2. Enrollment & CourseGroupMembership
    cg_stale = CourseGroup.objects.create(
        course=c_active,
        kind=CourseGroup.Kind.SECTION,
        external_id="sec-stale",
        name="Section Stale",
    )
    ext_user_stale_enr = ExternalUser.objects.create(
        connector=connector,
        external_user_id="learner-stale",
        username="learner_stale",
        last_seen_at=now,
    )
    enr_stale_ended = Enrollment.objects.create(
        course=c_active,
        external_user=ext_user_stale_enr,
        role=Enrollment.Role.LEARNER,
        is_active=False,
        ended_at=past_stale,
    )
    cgm_stale = CourseGroupMembership.objects.create(
        group=cg_stale,
        enrollment=enr_stale_ended,
    )

    ext_user_recent_enr = ExternalUser.objects.create(
        connector=connector,
        external_user_id="learner-recent",
        username="learner_recent",
        last_seen_at=now,
    )
    enr_recent_ended = Enrollment.objects.create(
        course=c_active,
        external_user=ext_user_recent_enr,
        role=Enrollment.Role.LEARNER,
        is_active=False,
        ended_at=past_recent,
    )

    ext_user_active_enr = ExternalUser.objects.create(
        connector=connector,
        external_user_id="learner-active",
        username="learner_active",
        last_seen_at=now,
    )
    enr_active = Enrollment.objects.create(
        course=c_active,
        external_user=ext_user_active_enr,
        role=Enrollment.Role.LEARNER,
        is_active=True,
    )

    # 3. ExternalUser (unlinked)
    eu_unlinked_stale = ExternalUser.objects.create(
        connector=connector,
        external_user_id="unlinked-stale",
        username="unlinked_stale",
        user=None,
        last_seen_at=past_stale,
    )
    eu_unlinked_recent = ExternalUser.objects.create(
        connector=connector,
        external_user_id="unlinked-recent",
        username="unlinked_recent",
        user=None,
        last_seen_at=past_recent,
    )

    # 4. ExternalUser (linked with user, no enrollments)
    eu_linked_stale = ExternalUser.objects.create(
        connector=connector,
        external_user_id="linked-stale",
        username="linked_username",
        user=test_user,
        last_seen_at=past_stale,
    )

    # 5. DeepLinkSession
    dl_stale = DeepLinkSession.objects.create(
        user=test_user,
        registration=test_lti_registration,
        deployment=test_lti_deployment,
        return_url="https://lms.example.edu/dl/return",
        expires_at=now - timedelta(days=2),
    )
    dl_recent = DeepLinkSession.objects.create(
        user=test_user,
        registration=test_lti_registration,
        deployment=test_lti_deployment,
        return_url="https://lms.example.edu/dl/return",
        expires_at=now + timedelta(hours=1),
    )

    # 6. SyncJob
    sj_stale = SyncJob.objects.create(
        connector=connector,
        course=c_active,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.SUCCEEDED,
        finished_at=past_stale,
    )
    sj_recent = SyncJob.objects.create(
        connector=connector,
        course=c_active,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.SUCCEEDED,
        finished_at=past_recent,
    )

    # --- Dry run check ---
    out_dry = io.StringIO()
    call_command("engage_purge_expired", dry_run=True, stdout=out_dry)
    output_dry = out_dry.getvalue()

    assert "[DRY-RUN] DeepLinkSession: 1 row(s) would be purged." in output_dry
    assert "[DRY-RUN] SyncJob: 1 row(s) would be purged." in output_dry
    assert "[DRY-RUN] Enrollment: 1 row(s) would be purged." in output_dry
    assert "[DRY-RUN] ExternalUser: 1 row(s) would be purged." in output_dry
    assert "[DRY-RUN] Course: 1 row(s) would be purged." in output_dry
    assert "[DRY-RUN] ExternalUser (clear username): 1 row(s) would be cleared." in output_dry
    assert "[DRY-RUN] Total: 5 row(s) would be purged, 1 row(s) would be cleared." in output_dry

    # Confirm rows still exist in DB after dry run
    assert Course.objects.filter(id=c_stale_archived.id).exists()
    assert Enrollment.objects.filter(id=enr_stale_ended.id).exists()
    assert ExternalUser.objects.filter(id=eu_unlinked_stale.id).exists()
    assert DeepLinkSession.objects.filter(id=dl_stale.id).exists()
    assert SyncJob.objects.filter(id=sj_stale.id).exists()

    # --- Live purge execution ---
    out_live = io.StringIO()
    call_command("engage_purge_expired", stdout=out_live)
    output_live = out_live.getvalue()

    assert "DeepLinkSession: 1 row(s) purged." in output_live
    assert "SyncJob: 1 row(s) purged." in output_live
    assert "Enrollment: 1 row(s) purged." in output_live
    assert "ExternalUser: 1 row(s) purged." in output_live
    assert "Course: 1 row(s) purged." in output_live
    assert "ExternalUser (clear username): 1 row(s) cleared." in output_live
    assert "Total: 5 row(s) purged, 1 row(s) cleared." in output_live

    # Course: stale archived deleted, space remains; recent archived & active kept
    assert not Course.objects.filter(id=c_stale_archived.id).exists()
    assert Organization.objects.filter(id=archived_space.id).exists()
    assert Course.objects.filter(id=c_recent_archived.id).exists()
    assert Course.objects.filter(id=c_active.id).exists()

    # Enrollment: stale ended deleted & cgm cascaded; recent ended & active kept
    assert not Enrollment.objects.filter(id=enr_stale_ended.id).exists()
    assert not CourseGroupMembership.objects.filter(id=cgm_stale.id).exists()
    assert Enrollment.objects.filter(id=enr_recent_ended.id).exists()
    assert Enrollment.objects.filter(id=enr_active.id).exists()

    # ExternalUser unlinked: stale deleted, recent kept
    assert not ExternalUser.objects.filter(id=eu_unlinked_stale.id).exists()
    assert ExternalUser.objects.filter(id=eu_unlinked_recent.id).exists()

    # ExternalUser linked: row kept, username cleared
    eu_linked_stale.refresh_from_db()
    assert eu_linked_stale.username == ""
    assert eu_linked_stale.user == test_user

    # DeepLinkSession: stale deleted, recent kept
    assert not DeepLinkSession.objects.filter(id=dl_stale.id).exists()
    assert DeepLinkSession.objects.filter(id=dl_recent.id).exists()

    # SyncJob: stale deleted, recent kept
    assert not SyncJob.objects.filter(id=sj_stale.id).exists()
    assert SyncJob.objects.filter(id=sj_recent.id).exists()


@pytest.mark.django_db
def test_purge_expired_custom_retention_days(
    test_user: User,
    test_login_provider: LoginProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test engage_purge_expired respects custom ENGAGE_SYNC_RETENTION_DAYS."""
    monkeypatch.setattr(settings, "ENGAGE_SYNC_RETENTION_DAYS", 10)

    now = timezone.now()
    connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Custom Retention Connector",
        login_provider=test_login_provider,
        base_url="https://retention10.example.edu",
        client_id="retention10-client",
        client_secret_env="RETENTION10_SECRET",
    )
    course = Course.objects.create(
        connector=connector,
        external_id="course-retention-10",
        title="Retention 10 Course",
    )
    ext_user1 = ExternalUser.objects.create(
        connector=connector,
        external_user_id="learner-retention10-1",
        username="learner_retention10_1",
    )
    ext_user2 = ExternalUser.objects.create(
        connector=connector,
        external_user_id="learner-retention10-2",
        username="learner_retention10_2",
    )

    # Ended 15 days ago (> 10 days) -> should be purged
    enr_15d = Enrollment.objects.create(
        course=course,
        external_user=ext_user1,
        role=Enrollment.Role.LEARNER,
        is_active=False,
        ended_at=now - timedelta(days=15),
    )
    # Ended 5 days ago (< 10 days) -> should be kept
    enr_5d = Enrollment.objects.create(
        course=course,
        external_user=ext_user2,
        role=Enrollment.Role.LEARNER,
        is_active=False,
        ended_at=now - timedelta(days=5),
    )

    call_command("engage_purge_expired")

    assert not Enrollment.objects.filter(id=enr_15d.id).exists()
    assert Enrollment.objects.filter(id=enr_5d.id).exists()


@pytest.mark.django_db
def test_purge_expired_deletes_enrollment_before_external_user_in_same_run(
    test_login_provider: LoginProvider,
) -> None:
    """Test enrollment is purged before external user so both are purged in a single run."""
    now = timezone.now()
    past_stale = now - timedelta(days=35)

    connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Purge Order Connector",
        login_provider=test_login_provider,
        base_url="https://purge-order.example.edu",
        client_id="purge-order-client",
        client_secret_env="PURGE_ORDER_SECRET",
    )
    course = Course.objects.create(
        connector=connector,
        external_id="course-purge-order",
        title="Purge Order Course",
        status=Course.Status.ACTIVE,
    )
    ext_user = ExternalUser.objects.create(
        connector=connector,
        external_user_id="order-learner",
        username="order_learner",
        user=None,
        last_seen_at=past_stale,
    )
    enr = Enrollment.objects.create(
        course=course,
        external_user=ext_user,
        role=Enrollment.Role.LEARNER,
        is_active=False,
        ended_at=past_stale,
    )

    out = io.StringIO()
    call_command("engage_purge_expired", stdout=out)
    output = out.getvalue()

    # Both must be purged in the same single invocation
    assert "Enrollment: 1 row(s) purged." in output
    assert "ExternalUser: 1 row(s) purged." in output
    assert not Enrollment.objects.filter(id=enr.id).exists()
    assert not ExternalUser.objects.filter(id=ext_user.id).exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_warns_on_stale_running_sync_job(
    test_login_provider: LoginProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test doctor warns if a connector has a stale RUNNING sync job."""
    monkeypatch.setenv(test_login_provider.client_secret_env, "secret123")
    connector = Connector.objects.create(
        kind=Connector.Kind.OPENEDX,
        name="Stale Job LMS",
        login_provider=test_login_provider,
        base_url="https://stale.example.edu",
        client_id="stale-client",
        client_secret_env="STALE_SECRET",
        sync_interval=timedelta(hours=1),
    )
    monkeypatch.setenv("STALE_SECRET", "secret456")

    stale_time = timezone.now() - timedelta(hours=3)
    job = SyncJob.objects.create(
        connector=connector,
        reason=SyncJob.Reason.SCHEDULE,
        status=SyncJob.Status.RUNNING,
    )
    SyncJob.objects.filter(id=job.id).update(claimed_at=stale_time)

    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    output = out.getvalue()
    assert "[WARN] Connector 'Stale Job LMS': stale RUNNING SyncJob" in output
    assert "claimed longer than 2 * sync_interval" in output


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_staticfiles_skipped_for_s3(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test staticfiles check is skipped when STATIC_STORAGE_BACKEND is s3."""
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "SECRET_KEY", "a-secure-secret-key-for-static-testing-12345")
    monkeypatch.setattr(settings, "SECURE_PROXY_SSL_HEADER", ("HTTP_X_FORWARDED_PROTO", "https"))
    monkeypatch.setattr(settings, "STATIC_STORAGE_BACKEND", "s3")
    # Non-existent static root should not cause failure
    monkeypatch.setattr(settings, "STATIC_ROOT", tmp_path / "does_not_exist")

    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "[OK]   Static files check skipped (STATIC_STORAGE_BACKEND=s3)." in out.getvalue()


class _RedirectingLmsHandler(http.server.BaseHTTPRequestHandler):
    """Answer the LMS root with a 301 to another path, and record each path requested."""

    def do_GET(self) -> None:
        """Record the request, then redirect the root and answer anything else with 200."""
        seen: list[str] = self.server.seen  # type: ignore[attr-defined]
        seen.append(self.path)
        if self.path == "/":
            self.send_response(301)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/followed")
        else:
            self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        """Keep test output quiet."""


@pytest.fixture
def redirecting_lms() -> Iterator[tuple[str, list[str]]]:
    """Serve a loopback LMS whose root answers 301, and yield its URL and the paths requested."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RedirectingLmsHandler)
    server.seen = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/", server.seen  # type: ignore[attr-defined]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_counts_a_redirect_as_reachable_and_never_follows_it(
    redirecting_lms: tuple[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An LMS root that 301s to a host the container cannot reach is still reachable.

    The redirect target is never requested. Following it is what made the probe report the LMS
    as unreachable, because the public name resolves to loopback inside the container.
    """
    url, seen = redirecting_lms
    monkeypatch.setenv("REDIRECT_LMS_SECRET", "dummy-secret-value")
    LoginProvider.objects.create(
        kind="openedx",
        name="Redirecting LMS",
        base_url=url,
        client_id="redirect-client",
        client_secret_env="REDIRECT_LMS_SECRET",
    )

    out = io.StringIO()
    call_command("engage_doctor", no_color=True, stdout=out)
    output = out.getvalue()

    assert "LoginProvider 'Redirecting LMS' endpoint reachable" in output
    assert "[status 301]" in output
    assert "unreachable" not in output
    assert seen == ["/"]


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
@pytest.mark.parametrize(
    ("base_url", "debug", "override", "expected_line"),
    [
        (
            "https://engage.example.edu",
            False,
            False,
            "[OK]   LTI Dynamic Registration will register",
        ),
        (
            "http://engage.example.edu",
            False,
            False,
            "[WARN] LTI Dynamic Registration is unavailable",
        ),
        ("http://engage.example.edu", True, False, "[OK]   LTI Dynamic Registration will register"),
        ("https://engage.example.edu", True, True, "[WARN] ENGAGE_DR_ALLOW_PRIVATE_HOSTS is on"),
    ],
)
def test_doctor_checks_dynamic_registration(
    monkeypatch: pytest.MonkeyPatch,
    base_url: str,
    debug: bool,
    override: bool,
    expected_line: str,
) -> None:
    """Registration needs a usable public URL, and the SSRF override is always flagged."""
    monkeypatch.setattr(settings, "ENGAGE_PUBLIC_BASE_URL", base_url)
    monkeypatch.setattr(settings, "DEBUG", debug)
    monkeypatch.setattr(settings, "ENGAGE_DR_ALLOW_PRIVATE_HOSTS", override)
    out = io.StringIO()
    with contextlib.suppress(CommandError):
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert expected_line in out.getvalue()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
@pytest.mark.parametrize("base_url", ["", "http://testserver"])
def test_doctor_does_not_report_a_missing_public_url_twice(
    monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    """An unset or placeholder URL is one failure, with no extra Dynamic Registration line."""
    monkeypatch.setattr(settings, "ENGAGE_PUBLIC_BASE_URL", base_url)
    out = io.StringIO()
    with contextlib.suppress(CommandError):
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "Dynamic Registration" not in out.getvalue()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_warns_on_insecure_local_and_exits_strict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Doctor warns when ENGAGE_INSECURE_LOCAL is enabled and exits 1 under --strict."""
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(
        settings, "SECRET_KEY", "a-very-long-and-secure-random-secret-key-123456789"
    )
    monkeypatch.setattr(settings, "SECURE_PROXY_SSL_HEADER", ("HTTP_X_FORWARDED_PROTO", "https"))
    monkeypatch.setattr(settings, "ENGAGE_PUBLIC_BASE_URL", "http://engage.example.edu")
    monkeypatch.setattr(settings, "ENGAGE_INSECURE_LOCAL", True)

    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    output = out.getvalue()
    assert (
        "[WARN] ENGAGE_INSECURE_LOCAL is on: session, CSRF, and LTI cookies omit the Secure "
        "flag over plain http://. Use only for local testing, never in production."
    ) in output

    strict_out = io.StringIO()
    with pytest.raises(SystemExit) as exc_info:
        call_command(
            "engage_doctor", skip_network=True, strict=True, no_color=True, stdout=strict_out
        )
    assert exc_info.value.code == 1
    assert "[WARN] ENGAGE_INSECURE_LOCAL is on:" in strict_out.getvalue()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_http_public_url_hint_mentions_insecure_local_only_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plain-http public URL warning mentions ENGAGE_INSECURE_LOCAL=1 only when unset."""
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "ENGAGE_PUBLIC_BASE_URL", "http://engage.example.edu")

    monkeypatch.setattr(settings, "ENGAGE_INSECURE_LOCAL", False)
    out_off = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out_off)
    assert "[WARN] ENGAGE_PUBLIC_BASE_URL uses http://" in out_off.getvalue()
    assert "ENGAGE_INSECURE_LOCAL=1" in out_off.getvalue()
    assert "ENGAGE_INSECURE_LOCAL is on" not in out_off.getvalue()

    monkeypatch.setattr(settings, "ENGAGE_INSECURE_LOCAL", True)
    out_on = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out_on)
    assert "[WARN] ENGAGE_PUBLIC_BASE_URL uses http://" in out_on.getvalue()
    assert "ENGAGE_INSECURE_LOCAL=1" not in out_on.getvalue()
    assert "[WARN] ENGAGE_INSECURE_LOCAL is on:" in out_on.getvalue()


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_strict_fails_on_insecure_local_alone(
    test_lti_registration: LTIRegistration,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Strict mode fails on check_insecure_local even when all other checks pass."""
    assert test_lti_registration.enabled
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(
        settings, "SECRET_KEY", "a-very-long-and-secure-random-secret-key-123456789"
    )
    monkeypatch.setattr(settings, "SECURE_PROXY_SSL_HEADER", ("HTTP_X_FORWARDED_PROTO", "https"))
    monkeypatch.setattr(settings, "ENGAGE_PUBLIC_BASE_URL", "https://engage.example.edu")
    monkeypatch.setattr(settings, "ENGAGE_INSECURE_LOCAL", True)
    monkeypatch.setattr(
        "engage.accounts.management.commands.engage_doctor.Command._is_postgres_superuser",
        lambda self: False,
    )

    out = io.StringIO()
    with pytest.raises(SystemExit) as exc_info:
        call_command("engage_doctor", skip_network=True, strict=True, no_color=True, stdout=out)
    assert exc_info.value.code == 1
    output = out.getvalue()
    assert output.count("[WARN]") == 1
    assert "[WARN] ENGAGE_INSECURE_LOCAL is on:" in output
    assert "1 warnings, 0 failures." in output


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
@pytest.mark.parametrize(
    ("debug", "base_url", "warns"),
    [
        (True, "https://engage.example.edu", True),
        # The whole network can reach a private address.
        (True, "http://192.168.1.20:8000", True),
        (True, "http://engage.local", True),
        (True, "http://notlocal.openedx.io", True),
        (False, "https://engage.example.edu", False),
        # make demo, a loopback address and tutor dev.
        (True, "http://localhost:8000", False),
        (True, "http://127.0.0.1:8000", False),
        (True, "http://[::1]:8000", False),
        (True, "http://engage.local.openedx.io:8010", False),
        # Unset and the placeholder already fail in the public address check.
        (True, "", False),
        (True, "http://testserver", False),
    ],
)
def test_doctor_warns_about_debug_mode_on_a_reachable_address(
    monkeypatch: pytest.MonkeyPatch, debug: bool, base_url: str, warns: bool
) -> None:
    """Debug mode is normal on this machine and dangerous anywhere others can reach."""
    monkeypatch.setattr(settings, "DEBUG", debug)
    monkeypatch.setattr(settings, "ENGAGE_PUBLIC_BASE_URL", base_url)
    monkeypatch.setattr(settings, "ENGAGE_DEMO_MODE", True)
    out = io.StringIO()
    with contextlib.suppress(CommandError):
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert ("[WARN] DJANGO_DEBUG is on" in out.getvalue()) is warns


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_names_the_test_switches_that_are_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The warning uses the variable names that the operator set, and only those that are on."""
    monkeypatch.setattr(settings, "DEBUG", True)
    monkeypatch.setattr(settings, "ENGAGE_PUBLIC_BASE_URL", "https://engage.example.edu")
    for attribute in ("ENABLE_FAKE_OAUTH", "ENABLE_FAKE_LMS", "ENABLE_FAKE_CANVAS"):
        monkeypatch.setattr(settings, attribute, False)
    monkeypatch.setattr(settings, "ENABLE_FAKE_SSO", True)
    monkeypatch.setattr(settings, "ENGAGE_DEMO_MODE", True)

    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)

    assert "Also remove ENGAGE_TEST_FAKE_SSO, ENGAGE_DEMO_MODE:" in out.getvalue()


# --- DatabaseCache table check: engage_doctor and /healthz?detail=1 ---

DATABASE_CACHE_BACKEND = "django.core.cache.backends.db.DatabaseCache"


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_reports_missing_database_cache_table() -> None:
    """A DatabaseCache whose table is missing fails the doctor until createcachetable runs."""
    table = "engage_doctor_missing_cache"
    with override_settings(
        CACHES={"default": {"BACKEND": DATABASE_CACHE_BACKEND, "LOCATION": table}}
    ):
        out = io.StringIO()
        with pytest.raises(CommandError):
            call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
        assert f"DatabaseCache table '{table}' is missing" in out.getvalue()
        assert "manage.py createcachetable" in out.getvalue()

        call_command("createcachetable", table, verbosity=0)
        try:
            out_ok = io.StringIO()
            call_command("engage_doctor", skip_network=True, no_color=True, stdout=out_ok)
            assert f"[OK]   DatabaseCache table '{table}' exists." in out_ok.getvalue()
        finally:
            with connection.cursor() as cursor:
                cursor.execute(f"DROP TABLE IF EXISTS {table}")


@pytest.mark.django_db
def test_healthz_detail_reports_database_cache_table_state(client: Client) -> None:
    """Staff detail marks a missing DatabaseCache table as degraded; plain healthz is unchanged."""
    table = "engage_healthz_missing_cache"
    learner = User.objects.create_user(email="learner-cache@example.edu", is_staff=False)
    staff = User.objects.create_user(email="ops-cache@example.edu", is_staff=True)
    with override_settings(
        CACHES={"default": {"BACKEND": DATABASE_CACHE_BACKEND, "LOCATION": table}}
    ):
        client.force_login(learner)
        assert client.get("/healthz?detail=1").json() == {"status": "ok"}

        client.force_login(staff)
        detail = client.get("/healthz?detail=1").json()
        assert detail["status"] == "degraded"
        assert detail["cache"] == {"backend": "database", "table": table, "present": False}
        assert "queues" in detail
        assert client.get("/healthz").json() == {"status": "ok"}

        call_command("createcachetable", table, verbosity=0)
        try:
            detail_ok = client.get("/healthz?detail=1").json()
            assert detail_ok["status"] == "ok"
            assert detail_ok["cache"]["present"] is True
        finally:
            with connection.cursor() as cursor:
                cursor.execute(f"DROP TABLE IF EXISTS {table}")


# --- Rate-limit cache warning: engage_doctor ---

_RATE_LIMIT_CACHE_NOTE = (
    "Rate limits are approximate and global API throttles are off; "
    "configure ENGAGE_CACHE_URL (Redis) for production."
)
_FILE_CACHE_NOTE = (
    "Rate limits are approximate on FileBasedCache; "
    "configure ENGAGE_CACHE_URL (Redis) for production."
)


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
@pytest.mark.parametrize(
    ("debug", "backend", "expected"),
    [
        (False, "django.core.cache.backends.db.DatabaseCache", _RATE_LIMIT_CACHE_NOTE),
        (False, "django.core.cache.backends.filebased.FileBasedCache", _FILE_CACHE_NOTE),
        (False, "django.core.cache.backends.redis.RedisCache", None),
        (False, "django.core.cache.backends.locmem.LocMemCache", None),
        (True, "django.core.cache.backends.db.DatabaseCache", None),
    ],
)
def test_doctor_notes_production_rate_limits_on_a_non_atomic_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    test_lti_registration: LTIRegistration,
    debug: bool,
    backend: str,
    expected: str | None,
) -> None:
    """Production rate limits on DatabaseCache or FileBasedCache are noted, never counted.

    The note is informational, so --strict still exits 0 on an otherwise clean install. The
    default Compose and Tutor installs run DatabaseCache, and every one of them would fail
    --strict if the note counted as a warning. The LTI registration keeps the no-providers
    warning from firing, so the install is clean apart from the cache backend. The role check
    is pinned to least-privilege, because a superuser role warns on PostgreSQL, and CI runs the
    suite as the postgres superuser.
    """
    monkeypatch.setattr(settings, "DEBUG", debug)
    monkeypatch.setattr(
        "engage.accounts.management.commands.engage_doctor.Command._is_postgres_superuser",
        lambda self: False,
    )
    monkeypatch.setattr(
        settings, "SECRET_KEY", "a-very-long-and-secure-random-secret-key-123456789"
    )
    monkeypatch.setattr(settings, "SECURE_PROXY_SSL_HEADER", ("HTTP_X_FORWARDED_PROTO", "https"))
    monkeypatch.setattr(
        "engage.accounts.management.commands.engage_doctor.database_cache_status",
        lambda: {"table": "engage_cache", "present": True},
    )
    if debug:  # Debug mode on a public address warns on its own.
        monkeypatch.setattr(settings, "ENGAGE_PUBLIC_BASE_URL", "http://localhost:8000")
    out = io.StringIO()
    with override_settings(CACHES={"default": {"BACKEND": backend, "LOCATION": str(tmp_path)}}):
        call_command("engage_doctor", skip_network=True, strict=True, no_color=True, stdout=out)

    output = out.getvalue()
    assert "0 warnings, 0 failures." in output
    if expected is None:
        assert "Rate limits are approximate" not in output
    else:
        assert f"[INFO] {expected}" in output
        assert f"[WARN] {expected}" not in output


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_reports_a_database_outage_instead_of_crashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the database down, the doctor reports one failure and skips the checks that need it.

    Every query and cursor goes through BaseDatabaseWrapper.ensure_connection, so a check that
    still ran would raise OperationalError, not the CommandError the doctor exits with.
    """
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(
        settings, "SECRET_KEY", "a-very-long-and-secure-random-secret-key-123456789"
    )
    monkeypatch.setattr(settings, "SECURE_PROXY_SSL_HEADER", ("HTTP_X_FORWARDED_PROTO", "https"))

    def database_down(self: BaseDatabaseWrapper) -> None:
        raise OperationalError("connection to server failed: connection refused")

    out = io.StringIO()
    with monkeypatch.context() as patched:
        patched.setattr(BaseDatabaseWrapper, "ensure_connection", database_down)
        with pytest.raises(CommandError) as exc_info:
            call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)

    assert "Doctor diagnostics found 1 failure(s)." in str(exc_info.value)
    output = out.getvalue()
    assert "[FAIL] Database connectivity failed: connection to server failed" in output
    assert "[INFO] Skipped the checks that read the database" in output
    assert "[OK]   SECRET_KEY is configured securely." in output
    assert "Migration check failed" not in output


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_doctor_reports_a_failed_cache_table_check_instead_of_crashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A database that cannot list its tables gives a FAIL line; the doctor still finishes."""
    unreachable = "server closed the connection unexpectedly"

    def _table_names() -> list[str]:
        raise OperationalError(unreachable)

    monkeypatch.setattr(connection.introspection, "table_names", _table_names)
    out = io.StringIO()
    with override_settings(
        CACHES={"default": {"BACKEND": DATABASE_CACHE_BACKEND, "LOCATION": "engage_cache"}}
    ):
        with pytest.raises(CommandError, match="failure"):
            call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    output = out.getvalue()
    assert f"[FAIL] DatabaseCache table check failed: {unreachable}" in output
    assert "Doctor diagnostics complete:" in output
