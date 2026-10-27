import os
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor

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
