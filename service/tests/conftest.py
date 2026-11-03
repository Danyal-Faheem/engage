import functools
import os
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection

os.environ.setdefault("DJANGO_DEBUG", "1")
os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-secret-key")


@pytest.fixture(autouse=True)
def _reset_rate_limit_counters() -> Iterator[None]:
    """Clear throttle counters around every test so they cannot leak between tests.

    Returns:
        Nothing; the counters are cleared before and after the test body.
    """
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
        private_key_pem=pem,
        public_jwk=jwk,
        is_active=True,
        activated_at=timezone.now(),
    )
