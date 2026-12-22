"""The checks of one install in order, for ``engage_doctor`` and for the setup page."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import partial

from . import install_checks, lms_checks
from .results import CheckResult, info, isolate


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


def all_checks(*, network: bool) -> tuple[Check, ...]:
    """List the checks in the order they run and are printed.

    Args:
        network: Whether the checks may send requests to other systems.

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
            partial(lms_checks.check_connectors, network),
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


def run_checks(*, network: bool) -> Iterator[tuple[Check, CheckResult]]:
    """Run every check and yield each finding as soon as it is known.

    A check that stops with an error becomes one failure, and the others still run.
    When the database is down, the checks that read it are skipped, so an outage is one reported
    failure and not an error from the first query.

    Args:
        network: Whether to send requests to other systems. Never pass True inside a web request.

    Yields:
        The check and one of its findings.
    """
    database_up = True
    skipped_noted = False
    for check in all_checks(network=network):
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
