import datetime
import functools
import os
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from django.core.cache import cache
from django.db import connection

from engage.secret_store import encrypt, generate_key
from local_server import LocalServer

os.environ.setdefault("DJANGO_DEBUG", "1")
os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-secret-key")


@pytest.fixture(autouse=True)
def _secrets_key(settings: Any) -> None:
    """Give every test a usable ENGAGE_SECRETS_KEY, so events can hold encrypted check-in values.

    Tests that need the key missing or invalid override ENGAGE_SECRETS_KEYS themselves.

    Args:
        settings: pytest-django settings fixture, restored after each test.
    """
    settings.ENGAGE_SECRETS_KEYS = (generate_key(),)


@pytest.fixture(autouse=True)
def _reset_rate_limit_counters(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Clear throttle counters around every test and hold the rate limiter's clock during it.

    Limits count per fixed window. With a moving clock, a test that spends a one-minute budget
    fails when the minute turns over before its last request.

    Args:
        monkeypatch: Pytest's monkeypatch fixture, which restores the clock after each test.

    Returns:
        Nothing; the counters are cleared before and after the test body.
    """
    now = time.time()
    monkeypatch.setattr("engage.project.ratelimit.time", SimpleNamespace(time=lambda: now))
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def race() -> Callable[..., list[BaseException | None]]:
    """Run callables on real threads released together, each on its own database connection.

    Returns:
        A function that returns, per callable, None on success or the exception it raised.
    """

    def run(*calls: Callable[[], object]) -> list[BaseException | None]:
        barrier = threading.Barrier(len(calls))

        def worker(call: Callable[[], object]) -> BaseException | None:
            try:
                barrier.wait()
                call()
                return None
            except Exception as exc:  # returned to the test so it can classify the outcome
                return exc
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            return list(pool.map(worker, calls))

    return run


@pytest.fixture
def wait_for_a_lock() -> Callable[[], None]:
    """Return a function that waits until another PostgreSQL session waits for a lock.

    A racing test calls it to force an order without a sleep that is only long enough by luck.
    """

    def wait() -> None:
        deadline = time.monotonic() + 10
        with connection.cursor() as cursor:
            while time.monotonic() < deadline:
                # Within a transaction the view would show the same answer each time.
                cursor.execute("SELECT pg_stat_clear_snapshot()")
                cursor.execute(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
                if cursor.fetchone()[0]:
                    return
                time.sleep(0.01)
        raise AssertionError("No session waited for a lock.")

    return wait


@functools.lru_cache(maxsize=1)
def _doctor_tool_key() -> tuple[str, dict[str, str]]:
    """Generate one RSA tool key pair for the whole session; generating one per test is slow.

    Returns:
        Tuple of (private key PEM, public JWK) for the cached key.
    """
    from engage.lti.tool_keys import generate_tool_key_pair

    return generate_tool_key_pair(kid="engage-doctor-test")


@pytest.fixture
def doctor_ready(db: Any, settings: Any) -> None:
    """Give engage_doctor the state a healthy install has: an active LTI tool key and a public URL.

    Args:
        db: Database access for the tool key row.
        settings: pytest-django settings, restored after the test.
    """
    from django.utils import timezone

    from engage.lti.models import ToolKey

    settings.ENGAGE_PUBLIC_BASE_URL = "https://engage.example.edu"
    pem, jwk = _doctor_tool_key()
    ToolKey.objects.create(
        kid=jwk["kid"],
        private_key_encrypted=encrypt(pem),
        public_jwk=jwk,
        is_active=True,
        activated_at=timezone.now(),
    )


@pytest.fixture
def local_server() -> Iterator[Callable[..., LocalServer]]:
    """Start LocalServers that are stopped after the test.

    Returns:
        A factory taking an optional (certificate path, key path) pair for HTTPS.
    """
    started: list[LocalServer] = []

    def start(tls: tuple[str, str] | None = None) -> LocalServer:
        server = LocalServer(tls)
        started.append(server)
        return server

    yield start
    for server in started:
        server.stop()


@pytest.fixture
def self_signed_cert(tmp_path: Path) -> Callable[..., tuple[str, str]]:
    """Write self-signed certificates for the given host names.

    Returns:
        A function taking a host name and returning (certificate path, key path). The
        certificate is its own trust anchor, so it can be used as REQUESTS_CA_BUNDLE.
    """

    def make(hostname: str) -> tuple[str, str]:
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
        now = datetime.datetime.now(datetime.UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256())
        )
        cert_path = tmp_path / f"{hostname}.crt"
        key_path = tmp_path / f"{hostname}.key"
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return str(cert_path), str(key_path)

    return make
