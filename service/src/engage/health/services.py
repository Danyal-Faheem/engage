"""The checks of one install in order, for ``engage_doctor`` and for the setup page."""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from importlib.metadata import PackageNotFoundError, version
from typing import Any, TypedDict

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone

from engage.accounts.models import User
from engage.jobs.services import enqueue
from engage.notifications.models import OutboundEmail
from engage.notifications.services import queue_email

from . import install_checks, lms_checks
from .models import HealthCheckRun
from .results import MORE_DETAIL, CheckResult, Level, info, isolate, warn

logger = logging.getLogger(__name__)

DOCS_URL = "https://github.com/Danyal-Faheem/engage/blob"
HEALTH_NETWORK_JOB = "health.network_checks"
# One connection check for the whole install in this time, whoever asks for it.
NETWORK_RUN_INTERVAL = timedelta(minutes=5)
# A connection check starts no new test after this many seconds. A test that has begun still ends
# by itself: it reads one page of a list, and each of its few requests has its own time limit.
NETWORK_RUN_SECONDS = 60
TEST_EMAIL_KIND = "setup_test"
TEST_EMAILS_PER_HOUR = 3


@dataclass(frozen=True)
class Check:
    """One check. The command and the setup page run the same ones.

    Attributes:
        id: Stable name, which the API sends.
        title: Short name for the page.
        doc: Page and section of the docs that explain the fix, such as
            ``configuration.md#core--security``.
        run: Yields what the check found. It may find nothing worth a line.
        reads_database: Whether the check is skipped while the database is unavailable.
    """

    id: str
    title: str
    doc: str
    run: Callable[[], Iterator[CheckResult]]
    reads_database: bool = False


_DATABASE = Check(
    "database",
    "Database",
    "configuration.md#core--security",
    install_checks.check_database,
)


def all_checks(*, network: bool, retry: bool = True) -> tuple[Check, ...]:
    """List the checks in the order they run and are printed.

    Args:
        network: Whether the checks may send requests to other systems.
        retry: Whether a connector's request that fails is tried again, which can take minutes.

    Returns:
        Every check. The database check is first, because it decides which others can run.
    """
    core = "configuration.md#core--security"
    course_data = "configuration.md#course-data--recommendations"
    static = "configuration.md#storage--static-assets"
    connector_setup = "operations.md#connector-setup"
    return (
        _DATABASE,
        Check("secret_key", "Secret key", core, install_checks.check_secret_key),
        Check("secrets_key", "Encryption key", core, install_checks.check_secrets_key),
        Check(
            "migrations",
            "Database migrations",
            "operations.md#upgrade-policy",
            install_checks.check_migrations,
            reads_database=True,
        ),
        Check(
            "cache_table",
            "Cache table",
            "configuration.md#audit-observability--rate-limiting",
            install_checks.check_cache_table,
            reads_database=True,
        ),
        Check(
            "sign_in",
            "Sign-in",
            "configuration.md#authentication--login-providers",
            partial(lms_checks.check_sign_in, network),
            reads_database=True,
        ),
        Check(
            "lti_registrations",
            "LTI tools",
            "operations.md#lti-signing-key",
            partial(lms_checks.check_lti_registrations, network),
            reads_database=True,
        ),
        Check(
            "connectors",
            "LMS connectors",
            connector_setup,
            partial(lms_checks.check_connectors, network, retry=retry),
            reads_database=True,
        ),
        Check(
            "tool_key",
            "LTI signing key",
            "operations.md#lti-signing-key",
            install_checks.check_tool_key,
            reads_database=True,
        ),
        Check(
            "failed_grades",
            "Grades for the LMS",
            "install/open-edx-tutor.md#repair-a-course-where-it-is-blank",
            lms_checks.check_failed_grades,
            reads_database=True,
        ),
        Check(
            "campus_time_zone",
            "Campus time zone",
            "operations.md#changing-the-campus-time-zone",
            install_checks.check_campus_time_zone,
            reads_database=True,
        ),
        Check(
            "rate_limit_cache",
            "Rate limits",
            "configuration.md#audit-observability--rate-limiting",
            install_checks.check_rate_limit_cache,
        ),
        Check("staticfiles", "Static files", static, install_checks.check_staticfiles),
        Check("public_url", "Public address", course_data, install_checks.check_public_base_url),
        Check(
            "imports",
            "Imports",
            "configuration.md#audit-observability--rate-limiting",
            install_checks.check_imports,
        ),
        Check("insecure_local", "Secure cookies", core, install_checks.check_insecure_local),
        Check("debug_exposed", "Debug mode", core, install_checks.check_debug_exposed),
        Check(
            "dynamic_registration",
            "LTI Dynamic Registration",
            course_data,
            install_checks.check_dynamic_registration,
        ),
        Check("proxy_ssl", "HTTPS proxy", core, install_checks.check_proxy_ssl),
    )


def run_checks(*, network: bool, retry: bool = True) -> Iterator[tuple[Check, CheckResult]]:
    """Run every check and yield each finding as soon as it is known.

    A check that stops with an error becomes one failure, and the others still run.
    When the database is down, the checks that read it are skipped, so an outage is one reported
    failure and not an error from the first query.

    Args:
        network: Whether to send requests to other systems. Never pass True inside a web request.
        retry: Whether a connector's request that fails is tried again, which can take minutes.

    Yields:
        The check and one of its findings.
    """
    database_up = True
    skipped_noted = False
    for check in all_checks(network=network, retry=retry):
        if check.reads_database and not database_up:
            if not skipped_noted:
                skipped_noted = True
                yield (
                    _DATABASE,
                    info(
                        "Skipped the checks that read the database (migrations, cache table, login "
                        "providers and LTI, LTI tool key, failed grades, campus time zone) "
                        "because it is unavailable."
                    ),
                )
            continue
        for result in isolate(check.title, check.run()):
            if check.id == _DATABASE.id and result.level == "fail":
                database_up = False
            yield check, result


class CheckRow(TypedDict):
    """One finding as the setup page gets it. It never holds the text for the command line."""

    check: str
    title: str
    level: Level
    message: str
    doc_url: str


class TooSoonError(Exception):
    """Someone asked again before the limit allows it.

    Attributes:
        seconds: How long to wait, rounded up.
    """

    def __init__(self, wait: timedelta) -> None:
        """Store how long to wait.

        Args:
            wait: Time until the limit allows another request.
        """
        super().__init__("Too soon.")
        self.seconds = max(1, math.ceil(wait.total_seconds()))


def doc_url(doc: str) -> str:
    """Return the public address of a section of the docs, for the installed version.

    Args:
        doc: Page and section, such as ``configuration.md#core--security``.

    Returns:
        The address. A version that is not a final release has no docs of its own, so it gets the
        docs of the main branch.
    """
    try:
        installed = version("engage-service")
    except PackageNotFoundError:
        installed = ""
    branch = f"v{installed}" if re.fullmatch(r"\d+\.\d+\.\d+", installed) else "main"
    return f"{DOCS_URL}/{branch}/docs/{doc}"


def _row(check: Check, result: CheckResult) -> CheckRow:
    """Build the row of one finding from its browser text."""
    return {
        "check": check.id,
        "title": check.title,
        "level": result.level,
        "message": result.page,
        "doc_url": doc_url(check.doc),
    }


def local_check_rows() -> list[CheckRow]:
    """Run every check that needs no request to another system.

    Returns:
        The findings, for the setup page.
    """
    return [_row(check, result) for check, result in run_checks(network=False)]


def request_network_checks(user: User) -> HealthCheckRun:
    """Ask the background worker to test the connections to the LMS.

    Which addresses are tested comes from the saved login providers, LTI registrations and
    connectors, never from the request. The limit is in the database, so it also holds while the
    cache is down.

    Args:
        user: The staff member who asks.

    Returns:
        The run, which waits for the worker.

    Raises:
        TooSoonError: If anybody asked in the last ``NETWORK_RUN_INTERVAL``.
    """
    now = timezone.now()
    newest = HealthCheckRun.objects.first()
    # A run dated in the future is from before a correction of the clock, so it is not recent.
    if newest is not None and now - NETWORK_RUN_INTERVAL < newest.created_at <= now:
        raise TooSoonError(newest.created_at + NETWORK_RUN_INTERVAL - now)
    with transaction.atomic():
        run = HealthCheckRun.objects.create(requested_by=user, created_at=now)
        slot = int(now.timestamp() // NETWORK_RUN_INTERVAL.total_seconds())
        job = enqueue(
            HEALTH_NETWORK_JOB,
            {"run": run.pk},
            dedupe_key=f"{HEALTH_NETWORK_JOB}:{slot}",
            max_attempts=1,
        )
        if job.payload != {"run": run.pk}:
            # Two people asked at the same moment. This undoes the second run.
            raise TooSoonError(NETWORK_RUN_INTERVAL)
    return run


def latest_network_run() -> HealthCheckRun | None:
    """Return the newest connection check for the setup page.

    Until it is finished, it carries the findings of the check before it. Otherwise a new check
    would make an open problem disappear.

    Returns:
        The run, or None when there is none, or when its table does not exist yet. The page then
        still loads and shows that the migrations are missing.
    """
    try:
        with transaction.atomic():
            newest = HealthCheckRun.objects.first()
            if newest is not None and newest.finished_at is None:
                finished = HealthCheckRun.objects.filter(finished_at__isnull=False).first()
                newest.results = finished.results if finished else []
            return newest
    except DatabaseError as exc:
        logger.warning("The setup page has no connection checks (%s)", type(exc).__name__)
        return None


def run_network_checks(payload: dict[str, Any]) -> None:
    """Test the connections and store what the setup page shows. The worker calls this.

    Args:
        payload: The ``run`` to fill in. A run that is gone or that a newer one replaced is left
            alone, so a worker that was down for a day does not repeat every request of that day.
    """
    run = HealthCheckRun.objects.filter(pk=payload["run"]).first()
    if run is None or HealthCheckRun.objects.filter(pk__gt=run.pk).exists():
        return
    run.started_at = timezone.now()
    run.save(update_fields=["started_at"])
    stop_at = time.monotonic() + NETWORK_RUN_SECONDS
    rows = []
    for check, result in run_checks(network=True, retry=False):
        if result.network:
            rows.append(_row(check, result))
        # The checks are lazy: the next test starts only when the loop asks for more.
        if time.monotonic() >= stop_at:
            rows.append(
                _row(
                    check,
                    warn(
                        f"The check stopped after {NETWORK_RUN_SECONDS} seconds, so it may have "
                        f"missed some connections. {MORE_DETAIL}"
                    ),
                )
            )
            break
    _finish_run(run, rows)


def close_failed_network_run(payload: dict[str, Any]) -> None:
    """Say on the setup page that a connection check broke, so that it does not wait forever.

    Args:
        payload: The payload of the failed job.
    """
    run = HealthCheckRun.objects.filter(pk=payload["run"], finished_at__isnull=True).first()
    if run is not None:
        _finish_run(
            run,
            [
                {
                    "check": "connections",
                    "title": "Connection check",
                    "level": "fail",
                    "message": f"The check stopped with an error. {MORE_DETAIL}",
                    "doc_url": doc_url("operations.md#setup-health-page"),
                }
            ],
        )


def _finish_run(run: HealthCheckRun, rows: list[CheckRow]) -> None:
    """Store the findings of a run and delete the older runs, which nothing shows any more."""
    run.results = rows
    run.finished_at = timezone.now()
    with transaction.atomic():
        run.save(update_fields=["results", "finished_at"])
        HealthCheckRun.objects.filter(pk__lt=run.pk).delete()


def queue_test_email(user: User) -> None:
    """Send a test email to the staff member who asks for it, and to nobody else.

    The limit counts the queued emails, so it also holds while the cache is down.

    Args:
        user: The staff member.

    Raises:
        ValidationError: If the account has no email address.
        TooSoonError: If the user already asked ``TEST_EMAILS_PER_HOUR`` times in the last hour.
    """
    if not user.email:
        raise ValidationError("Your account has no email address, so there is nowhere to send it.")
    now = timezone.now()
    hour = timedelta(hours=1)
    recent = list(
        OutboundEmail.objects.filter(
            user=user, kind=TEST_EMAIL_KIND, created_at__range=(now - hour, now)
        )
        .order_by("created_at")
        .values_list("created_at", flat=True)
    )
    if len(recent) >= TEST_EMAILS_PER_HOUR:
        raise TooSoonError(recent[0] + hour - now)
    queue_email(
        recipient=user.email,
        subject=f"Test email from {settings.ENGAGE_BRAND_NAME}",
        body=(
            "You asked for this email on the setup page of Engage. It arrived, so Engage can send "
            "email. You do not need to do anything."
        ),
        kind=TEST_EMAIL_KIND,
        user=user,
        # A double click sends one email.
        dedupe_key=f"{TEST_EMAIL_KIND}:{user.pk}:{int(now.timestamp()) // 60}",
    )
