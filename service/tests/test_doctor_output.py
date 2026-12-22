"""The exact text and exit code of ``engage_doctor``, for several installs.

Operators and init jobs read this output, so a change here must be on purpose. Each case builds an
install, runs the command and compares the whole report with a file in ``fixtures/doctor``. To
accept a change, run this file with ``UPDATE_DOCTOR_FIXTURES=1`` and read the diff.
"""

from __future__ import annotations

import io
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.x509.oid import NameOID
from django.conf import settings as django_settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection
from django.db.backends.base.base import BaseDatabaseWrapper

from engage.accounts.models import User
from engage.connectors.adapters import OpenEdxConnectorAdapter
from engage.connectors.models import Connector, Course, SyncJob
from engage.events.models import Event
from engage.identity.models import LoginProvider, SAMLProviderConfig
from engage.lti.models import LTIRegistration, ToolKey
from engage.organizations.models import Organization
from engage.secret_store import encrypt, generate_key
from local_server import LocalServer, RecordedRequest, StubResponse

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(
        "sqlite" not in django_settings.DATABASES["default"]["ENGINE"],
        reason="the report names the database engine and the rights of its role",
    ),
]

FIXTURES = Path(__file__).parent / "fixtures" / "doctor"
NOW = datetime(2026, 10, 5, 12, 0, tzinfo=UTC)
HEALTHY_KEY = "a-very-long-and-secure-random-secret-key-123456789"
CACHE_TABLE = "engage_doctor_cache"
CONNECTOR = Connector.Kind.OPENEDX


@dataclass
class Install:
    """What a case may change: the settings, the environment and a server on this machine."""

    settings: Any
    monkeypatch: pytest.MonkeyPatch
    server: Callable[..., LocalServer]
    tmp_path: Path


def _id(number: int) -> uuid.UUID:
    """Return a fixed primary key, because the report prints them."""
    return uuid.UUID(int=number)


def _certificate(key: Any, *, starts: int = -10, ends: int = 10) -> str:
    """Return a PEM certificate for ``key`` that is valid between two day offsets from NOW."""
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "saml.example.edu")])
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(NOW + timedelta(days=starts))
        .not_valid_after(NOW + timedelta(days=ends))
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
        .decode()
    )


def _pem(key: Any) -> str:
    """Return a private key as PEM text."""
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _provider(number: int, kind: str, name: str, **fields: Any) -> LoginProvider:
    """Create an enabled login provider without its form checks, as an old row could be."""
    if kind not in {"oidc", "saml"}:
        fields = {"base_url": f"https://lms{number}.example.edu", "client_id": "login", **fields}
    provider = LoginProvider(id=_id(number), kind=kind, name=name, enabled=True, **fields)
    LoginProvider.objects.bulk_create([provider])
    return provider


def _saml(number: int, name: str, **fields: Any) -> None:
    """Create an enabled SAML provider with a configuration that is complete unless changed."""
    provider = _provider(number, "saml", name)
    config = {
        "idp_entity_id": "https://idp.example.edu/entity",
        "idp_sso_url": "https://idp.example.edu/sso",
        "idp_x509_cert_pem": _certificate(ec.generate_private_key(ec.SECP256R1())),
        **fields,
    }
    SAMLProviderConfig.objects.bulk_create([SAMLProviderConfig(provider=provider, **config)])


def _registration(number: int, issuer: str, **fields: Any) -> LTIRegistration:
    """Create an enabled LTI registration."""
    values = {
        "client_id": "engage-tool",
        "auth_login_url": f"{issuer}/auth",
        "auth_token_url": f"{issuer}/token",
        "platform_jwks_url": f"{issuer}/jwks",
        **fields,
    }
    return LTIRegistration.objects.create(id=_id(number), issuer=issuer, **values)


def _connector(number: int, name: str, kind: str = CONNECTOR, **fields: Any) -> Connector:
    """Create an enabled connector without its form checks."""
    values = {
        "base_url": f"https://lms{number}.example.edu",
        "client_id": f"connector-{number}",
        "client_secret_env": "CONNECTOR_SECRET",
        **fields,
    }
    connector = Connector(id=_id(number), kind=kind, name=name, **values)
    Connector.objects.bulk_create([connector])
    return connector


def _tool_key(private_key: str, *, is_active: bool = True) -> None:
    """Store an LTI tool key with this private half."""
    ToolKey.objects.create(
        kid="tool-key-1", private_key_encrypted=private_key, public_jwk={}, is_active=is_active
    )


def _production(install: Install) -> None:
    """Settings of a healthy production install, with a tool key that works."""
    static_root = install.tmp_path / "static"
    static_root.mkdir()
    (static_root / "staticfiles.json").write_text("{}")
    install.monkeypatch.setenv("CONNECTOR_SECRET", "connector-secret-value")
    install.monkeypatch.setenv("LOGIN_SECRET", "login-secret-value")
    install.settings.DEBUG = False
    install.settings.SECRET_KEY = HEALTHY_KEY
    install.settings.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    install.settings.ENGAGE_PUBLIC_BASE_URL = "https://engage.example.edu"
    install.settings.ENGAGE_TIME_ZONE = "Asia/Dubai"
    install.settings.STATIC_STORAGE_BACKEND = "local"
    install.settings.STATIC_ROOT = static_root
    install.settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": CACHE_TABLE,
        }
    }
    call_command("createcachetable", CACHE_TABLE, verbosity=0)
    from cryptography.hazmat.primitives.asymmetric import rsa

    _tool_key(encrypt(_pem(rsa.generate_private_key(public_exponent=65537, key_size=2048))))


def healthy(install: Install) -> None:
    """A production install where every check passes."""
    _production(install)
    openedx = _provider(1, "openedx", "Open edX", client_secret_env="LOGIN_SECRET")
    _provider(
        2,
        "oidc",
        "Campus",
        issuer="https://id.example.edu",
        client_id="engage",
        client_secret_encrypted=encrypt("stored"),
        scopes="openid email",
    )
    key = ec.generate_private_key(ec.SECP256R1())
    _saml(
        3,
        "Shibboleth",
        authn_requests_signed=True,
        sp_x509_cert_pem=_certificate(key),
        sp_private_key_encrypted=encrypt(_pem(key)),
    )
    registration = _registration(4, "https://lms.example.edu")
    _connector(5, "Rosters", login_provider=openedx, registration=registration)
    _connector(6, "NRPS", Connector.Kind.LTI_NRPS, registration=registration, client_secret_env="")


def login_problems(install: Install) -> None:
    """Every problem a login provider can have."""
    _production(install)
    install.monkeypatch.setenv("BOTH_SECRETS", "from-the-environment")
    install.monkeypatch.setenv("BAD_PEM", "not a key")
    install.monkeypatch.setenv("ED_KEY", _pem(ed25519.Ed25519PrivateKey.generate()))
    unreadable = encrypt("stored")
    key = ec.generate_private_key(ec.SECP256R1())
    other_key = ec.generate_private_key(ec.SECP256R1())
    expired = _certificate(key, starts=-10, ends=-1)
    future = _certificate(key, starts=1, ends=10)

    _provider(10, "unknown", "Unknown kind", client_secret_env="MISSING_SECRET")
    _provider(11, "moodle", "Blocked name", client_secret_env="DATABASE_URL")
    _provider(12, "canvas", "Unreadable", client_secret_encrypted=unreadable)
    _provider(
        13,
        "moodle",
        "Both",
        client_secret_env="BOTH_SECRETS",
        client_secret_encrypted=unreadable,
    )
    _provider(20, "oidc", "OIDC blank", issuer=" ", client_id=" ", scopes="")
    _provider(
        21,
        "oidc",
        "OIDC bad URLs",
        issuer="http://id.example.edu",
        discovery_url="ftp://id.example.edu",
        client_id="engage",
        scopes="email profile",
        client_secret_env="LOGIN_SECRET",
    )
    _provider(30, "saml", "SAML without settings")
    _saml(
        31,
        "SAML empty",
        idp_entity_id="",
        idp_sso_url="",
        idp_x509_cert_pem="",
        authn_requests_signed=True,
    )
    _saml(
        32,
        "SAML expired",
        idp_sso_url="http://idp.example.edu/sso",
        idp_x509_cert_pem=expired,
        idp_x509_cert_rollover_pem=expired,
        authn_requests_signed=True,
        sp_x509_cert_pem=expired,
        sp_private_key_env="BAD_PEM",
    )
    _saml(
        33,
        "SAML too early",
        idp_sso_url="ftp://idp.example.edu/sso",
        idp_x509_cert_pem=future,
        idp_x509_cert_rollover_pem=future,
        authn_requests_signed=True,
        sp_x509_cert_pem=future,
        sp_private_key_env="ED_KEY",
    )
    _saml(
        34,
        "SAML broken text",
        idp_x509_cert_pem="broken",
        idp_x509_cert_rollover_pem="broken",
        authn_requests_signed=True,
        sp_x509_cert_pem="broken",
        sp_private_key_encrypted=encrypt(_pem(key)),
    )
    _saml(
        35,
        "SAML wrong pair",
        authn_requests_signed=True,
        sp_x509_cert_pem=_certificate(other_key),
        sp_private_key_encrypted=encrypt(_pem(key)),
    )
    # The key that encrypted the stored secrets and the tool key is gone, except for one row.
    install.settings.ENGAGE_SECRETS_KEYS = (generate_key(),)
    SAMLProviderConfig.objects.filter(provider_id=_id(35)).update(
        sp_private_key_encrypted=encrypt(_pem(key))
    )


def connector_problems(install: Install) -> None:
    """Every problem a connector and its queue can have, without network checks."""
    _production(install)
    install.monkeypatch.setenv("HTTPS_PROXY", "http://user:proxy-pass@proxy.example.edu:3128")
    login = _provider(
        1,
        "openedx",
        "Open edX",
        client_id="shared",
        client_secret_env="LOGIN_SECRET",
    )
    _connector(40, "Shared client", login_provider=login, client_id="shared")
    _connector(41, "Plain http", base_url="http://lms41.example.edu")
    _connector(42, "No secret", client_secret_env="MISSING_SECRET")
    _connector(49, "No secret named", Connector.Kind.MOODLE, client_secret_env="")
    off = _registration(43, "https://off.example.edu", enabled=False)
    no_token = _registration(44, "https://no-token.example.edu", auth_token_url="")
    ready = _registration(45, "https://ready.example.edu")
    for number, registration in ((46, off), (47, no_token), (48, ready)):
        _connector(
            number,
            f"NRPS {number}",
            Connector.Kind.LTI_NRPS,
            registration=registration,
            client_secret_env="",
        )
    ToolKey.objects.all().delete()

    waiting = _connector(50, "Waiting")
    SyncJob.objects.create(
        id=_id(51), connector=waiting, reason="schedule", not_before=NOW - timedelta(hours=13)
    )
    crashed = _connector(52, "Crashed")
    SyncJob.objects.create(
        id=_id(53),
        connector=crashed,
        reason="schedule",
        status="running",
        claimed_at=NOW - timedelta(hours=13),
    )
    failing = _connector(54, "Failing")
    for number in range(7):
        course = Course.objects.create(
            connector=failing, external_id=f"course-v1:Edu+C{number}+2026", title="Course"
        )
        SyncJob.objects.create(
            connector=failing,
            course=course,
            reason="schedule",
            status="failed" if number % 2 else "queued",
            attempts=3 + number,
            not_before=NOW + timedelta(hours=1),
            error_code="auth_failed",
            error_detail="HTTP 401 POST /courses/{course_key}" if number else "",
        )


def settings_problems(install: Install) -> None:
    """A new production install where nobody set anything."""
    _production(install)
    install.settings.SECRET_KEY = "CHANGE_ME"
    install.settings.ENGAGE_SECRETS_KEYS = ()
    install.settings.ENGAGE_PUBLIC_BASE_URL = ""
    install.settings.ENGAGE_TIME_ZONE = ""
    install.settings.ENGAGE_INSECURE_LOCAL = True
    install.settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = True
    install.settings.SECURE_PROXY_SSL_HEADER = None
    install.settings.STATIC_ROOT = install.tmp_path / "nowhere"
    install.settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": "engage_no_such_table",
        }
    }
    ToolKey.objects.all().delete()
    _saml(1, "Shibboleth")


def settings_warnings(install: Install) -> None:
    """Weak settings, events in another time zone and a tool key stored as plain text."""
    _production(install)
    install.settings.SECRET_KEY = "short"
    install.settings.ENGAGE_PUBLIC_BASE_URL = "http://engage.example.edu"
    install.settings.ENGAGE_TIME_ZONE = ""
    install.settings.STATIC_ROOT = install.tmp_path
    install.settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
            "LOCATION": str(install.tmp_path),
        }
    }
    ToolKey.objects.update(private_key_encrypted="-----BEGIN PRIVATE KEY-----")
    staff = User.objects.create_user(email="staff@example.edu")
    club = Organization.objects.create(name="Chess", slug="chess", created_by=staff)
    Event.objects.create(
        organization=club,
        creator=staff,
        title="Chess night",
        starts_at=NOW,
        ends_at=NOW + timedelta(hours=1),
        timezone="America/New_York",
    )


def debug_on_a_public_address(install: Install) -> None:
    """A development install that other machines can reach."""
    _production(install)
    install.settings.DEBUG = True
    install.settings.SECRET_KEY = "local-development-only"
    install.settings.SECURE_PROXY_SSL_HEADER = None
    install.settings.ENABLE_FAKE_SSO = True
    install.settings.ENGAGE_DEMO_MODE = True


def debug_on_this_machine(install: Install) -> None:
    """A development install with static files on S3 and the placeholder address."""
    _production(install)
    install.settings.DEBUG = True
    install.settings.SECURE_PROXY_SSL_HEADER = None
    install.settings.ENGAGE_PUBLIC_BASE_URL = "http://testserver"


def static_files_on_s3(install: Install) -> None:
    """A production install that keeps static files in S3 and whose migrations are behind."""
    _production(install)
    install.settings.STATIC_STORAGE_BACKEND = "s3"

    class Pending:
        app_label = "events"
        name = "9999_later"

    install.monkeypatch.setattr(
        "django.db.migrations.executor.MigrationExecutor.migration_plan",
        lambda self, targets: [(Pending, False)],
    )


def database_down(install: Install) -> None:
    """The database refuses connections."""
    _production(install)

    def refuse(self: BaseDatabaseWrapper) -> None:
        raise OperationalError("connection to server at db.internal failed: refused")

    install.monkeypatch.setattr(BaseDatabaseWrapper, "ensure_connection", refuse)


def database_half_down(install: Install) -> None:
    """The database accepts connections and then fails the first queries of three checks."""
    _production(install)

    def broken(*args: object, **kwargs: object) -> Any:
        raise OperationalError("server closed the connection")

    install.settings.ENGAGE_TIME_ZONE = ""
    install.monkeypatch.setattr(connection.introspection, "table_names", broken)
    install.monkeypatch.setattr(
        "django.db.migrations.executor.MigrationExecutor.migration_plan", broken
    )
    install.monkeypatch.setattr(Event.objects, "order_by", broken)


def network(install: Install) -> None:
    """Network checks against an LMS on the internal network, with each kind of answer."""
    _production(install)
    server = install.server()

    def respond(request: RecordedRequest) -> StubResponse:
        status = int(request.path.strip("/").split("/")[0])
        headers = {"Location": "https://lms.example.edu/"} if status == 301 else {}
        return StubResponse(status, headers=headers, body=b"{}")

    server.responder = respond
    internal = f"http://127.0.0.1:{server.port}"
    for number, status in enumerate((200, 301, 403, 404, 503)):
        _provider(
            60 + number,
            "openedx",
            f"Answers {status}",
            internal_base_url=f"{internal}/{status}",
            client_secret_env="LOGIN_SECRET",
        )
    _provider(
        70,
        "moodle",
        "Down",
        internal_base_url="http://127.0.0.1:1",
        client_secret_env="LOGIN_SECRET",
    )
    # Without an internal URL, sign-in reaches a private address here, and OIDC refuses it.
    _provider(74, "canvas", "Private", base_url=f"{internal}/200", client_secret_env="LOGIN_SECRET")
    _provider(
        75,
        "oidc",
        "Private OIDC",
        issuer=f"{internal}/200",
        client_id="engage",
        client_secret_env="LOGIN_SECRET",
    )
    for number, status in enumerate((200, 404)):
        _registration(
            71 + number,
            f"https://jwks{status}.example.edu",
            trusted_internal_jwks_url=f"{internal}/{status}/jwks?format=json",
        )

    findings: dict[str, list[str]] = {
        "Works": [],
        "Refused": ["Courses API check failed: [auth_failed] Upstream authentication failed"],
    }

    def check(self: OpenEdxConnectorAdapter) -> list[str]:
        if self.connector.name not in findings:
            raise RuntimeError("Authorization: Bearer a-token")
        return findings[self.connector.name]

    install.monkeypatch.setattr(OpenEdxConnectorAdapter, "check", check)
    for number, name in enumerate((*findings, "Crashes")):
        _connector(80 + number, name)


CASES: list[tuple[Callable[[Install], None], dict[str, bool]]] = [
    (healthy, {"skip_network": True, "strict": True}),
    (login_problems, {"skip_network": True}),
    (connector_problems, {"skip_network": True}),
    (settings_problems, {"skip_network": True}),
    (settings_warnings, {"skip_network": True}),
    (debug_on_a_public_address, {"skip_network": True, "strict": True}),
    (debug_on_this_machine, {"skip_network": True}),
    (static_files_on_s3, {"skip_network": True}),
    (database_down, {"skip_network": True}),
    (database_half_down, {"skip_network": True}),
    (network, {"strict": True}),
]


@pytest.mark.parametrize(
    ("build", "options"), CASES, ids=[build.__name__ for build, _options in CASES]
)
def test_doctor_output_is_unchanged(
    build: Callable[[Install], None],
    options: dict[str, bool],
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    local_server: Callable[..., LocalServer],
    tmp_path: Path,
) -> None:
    """The report and the exit code are exactly those of the stored file."""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    build(Install(settings, monkeypatch, local_server, tmp_path))

    out = io.StringIO()
    ending = "exit code 0"
    with monkeypatch.context():
        try:
            call_command("engage_doctor", no_color=True, stdout=out, **options)
        except CommandError as error:
            ending = f"CommandError: {error}"
        except SystemExit as error:
            ending = f"exit code {error.code}"
    monkeypatch.undo()

    report = out.getvalue().replace(str(tmp_path), "<tmp>")
    report = re.sub(r"127\.0\.0\.1:\d{4,}", "127.0.0.1:<port>", report) + ending + "\n"
    stored = FIXTURES / f"{build.__name__}.txt"
    if os.environ.get("UPDATE_DOCTOR_FIXTURES"):
        stored.write_text(report)
    assert report == stored.read_text()
