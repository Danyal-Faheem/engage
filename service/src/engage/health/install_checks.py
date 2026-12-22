"""Checks of the settings, the database and the LTI signing key. None of them uses the network."""

from __future__ import annotations

import os
from collections.abc import Iterator
from urllib.parse import urlparse

from django.conf import settings
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Count

from engage.events.models import Event
from engage.identity.models import is_loopback_host
from engage.lti.models import ToolKey
from engage.lti.services import PublicUrlNotConfiguredError, public_base_url
from engage.lti.tool_keys import (
    MissingToolKeyError,
    UnreadableToolKeyError,
    get_active_tool_key,
    signing_key,
)
from engage.project.cache_health import DATABASE_CACHE_BACKEND, database_cache_status
from engage.secret_store import key_problem

from .results import CheckResult, exception_label, fail, info, ok, warn

_INSECURE_SECRET_KEYS: frozenset[str] = frozenset(
    {
        "",
        "CHANGE_ME",
        "CHANGE_ME_generate_a_long_random_value",
        "local-development-only",
        "dev-only-insecure-secret-key-change-me",
    }
)

# The development default for ENGAGE_PUBLIC_BASE_URL. A launch URL built from it is dead.
PLACEHOLDER_PUBLIC_BASE_URL = "http://testserver"
FILE_BASED_CACHE_BACKEND = "django.core.cache.backends.filebased.FileBasedCache"
# Names an event may carry for UTC. None of them says that the campus is in another zone.
_UTC_NAMES = frozenset({"UTC", "Etc/UTC", "GMT", "Etc/GMT"})
# Days above which keeping what an import file said about people needs a reason.
_LONG_IMPORT_RETENTION_DAYS = 365
_LONG_UNCLAIMED_DAYS = 3650


def check_secret_key() -> Iterator[CheckResult]:
    """Validate SECRET_KEY configuration and entropy."""
    secret_key: str = getattr(settings, "SECRET_KEY", "")
    debug: bool = getattr(settings, "DEBUG", False)
    is_insecure = (
        not secret_key
        or secret_key in _INSECURE_SECRET_KEYS
        or secret_key.upper().startswith("CHANGE_ME")
    )

    if debug:
        if is_insecure or len(secret_key) < 32:
            yield warn(
                "SECRET_KEY uses an insecure dev key with DEBUG=True; "
                "use a strong secret in production."
            )
        else:
            yield ok("SECRET_KEY is configured.")
    else:
        if is_insecure:
            yield fail(
                "SECRET_KEY is insecure or unset while DEBUG=False; "
                "a secure secret must be configured."
            )
        elif len(secret_key) < 32:
            yield warn(
                "SECRET_KEY is shorter than 32 characters; use a high-entropy secret in production."
            )
        else:
            yield ok("SECRET_KEY is configured securely.")


def is_postgres_superuser() -> bool:
    """Check if the current PostgreSQL database user has superuser privileges.

    Returns:
        True if current_user has rolsuper, False otherwise.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user;")
        row = cursor.fetchone()
        return bool(row and row[0])


def check_database() -> Iterator[CheckResult]:
    """Validate database connectivity and role privileges.

    It fails only when the database does not accept connections, so that the checks that read the
    database can be skipped.
    """
    try:
        connection.ensure_connection()
    except Exception as exc:
        yield fail(
            "Engage cannot connect to the database.",
            command=f"Database connectivity failed: {exception_label(exc)}",
        )
        return

    if connection.vendor == "postgresql":
        try:
            if is_postgres_superuser():
                yield warn(
                    "Database connected as superuser; use a least-privilege "
                    "application role in production."
                )
            else:
                yield ok("Database connected with least-privilege role.")
        except Exception as exc:
            yield warn(
                "Engage could not read the rights of its database role.",
                command=f"Could not verify PostgreSQL superuser status: {exception_label(exc)}",
            )
    else:
        yield ok(f"Database connected ({connection.vendor}).")


def check_migrations() -> Iterator[CheckResult]:
    """Verify that all database migrations are applied."""
    try:
        executor = MigrationExecutor(connection)
        leaf_nodes = executor.loader.graph.leaf_nodes()
        plan = executor.migration_plan(leaf_nodes)
        if plan:
            unapplied = [
                f"{migration.app_label}.{migration.name}" for migration, _backwards in plan
            ]
            yield fail(
                f"Unapplied database migrations detected ({len(unapplied)}): {', '.join(unapplied)}"
            )
        else:
            yield ok("All database migrations are applied.")
    except Exception as exc:
        yield fail(
            "Engage could not find out whether all database migrations are applied.",
            command=f"Migration check failed: {exception_label(exc)}",
        )


def check_staticfiles() -> Iterator[CheckResult]:
    """Validate staticfiles directory and manifest in production."""
    debug: bool = getattr(settings, "DEBUG", False)
    if debug:
        yield ok("Static files manifest check skipped (DEBUG=True).")
        return

    if getattr(settings, "STATIC_STORAGE_BACKEND", "") == "s3":
        yield ok("Static files check skipped (STATIC_STORAGE_BACKEND=s3).")
        return

    static_root = getattr(settings, "STATIC_ROOT", None)
    if not static_root or not os.path.isdir(str(static_root)):
        yield fail(
            "The STATIC_ROOT directory does not exist.",
            command=f"STATIC_ROOT directory does not exist: {static_root}",
        )
        return

    manifest_path = os.path.join(str(static_root), "staticfiles.json")
    if not os.path.isfile(manifest_path):
        yield fail(
            "The static files are not collected. Run 'collectstatic' before running in production.",
            command=(
                f"Staticfiles manifest missing at {manifest_path}; "
                "run 'collectstatic' before running in production."
            ),
        )
    else:
        yield ok(
            "The static files are collected.",
            command=f"Static files manifest found at {manifest_path}.",
        )


def check_secrets_key() -> Iterator[CheckResult]:
    """Validate ENGAGE_SECRETS_KEY, which check-in, LTI signing and the Moodle wizard need.

    A missing key fails rather than warns: each new event stores its check-in PIN under the key,
    so check-in stops working until it is set. The check reads no database.
    """
    problem = key_problem()
    if problem is None:
        yield ok("ENGAGE_SECRETS_KEY is valid.")
        return
    yield fail(
        f"{problem.detail} Event check-in, LTI signing and the Moodle connect wizard need a "
        "valid key. "
        "Generate one with: python -c 'from cryptography.fernet import Fernet; "
        "print(Fernet.generate_key().decode())'"
    )


def check_cache_table() -> Iterator[CheckResult]:
    """Verify the DatabaseCache table exists when DatabaseCache is the default cache.

    Until the table exists, every cache read and write raises. Rate limits and API throttles
    fail open, but other cache users do not, so a missing table is a failure.
    """
    try:
        status = database_cache_status()
    except Exception as exc:
        yield fail(
            "Engage could not find out whether the cache table exists.",
            command=f"DatabaseCache table check failed: {exception_label(exc)}",
        )
        return
    if status is None:
        return
    table = f"DatabaseCache table '{status['table']}'"
    if status["present"]:
        yield ok("The cache table exists.", command=f"{table} exists.")
        return
    problem = (
        "is missing; cache reads and writes fail until it exists. Run: manage.py createcachetable"
    )
    yield fail(f"The cache table {problem}", command=f"{table} {problem}")


def check_rate_limit_cache() -> Iterator[CheckResult]:
    """Note in production when rate limits run on a cache without atomic counters.

    DatabaseCache and FileBasedCache have no atomic increment, so concurrent requests can
    overshoot a limit. DatabaseCache also turns off the global API throttles. This is an
    informational note, not a warning: the default Compose and Tutor installs use DatabaseCache,
    so counting it would make ``--strict`` fail on every one of them. Only installs with DEBUG
    off are noted. Redis and locmem are not noted.
    """
    if getattr(settings, "DEBUG", False):
        return
    backend = str(settings.CACHES.get("default", {}).get("BACKEND", ""))
    if backend == DATABASE_CACHE_BACKEND:
        yield info(
            "Rate limits are approximate and global API throttles are off; "
            "configure ENGAGE_CACHE_URL (Redis) for production."
        )
    elif backend == FILE_BASED_CACHE_BACKEND:
        yield info(
            "Rate limits are approximate on FileBasedCache; "
            "configure ENGAGE_CACHE_URL (Redis) for production."
        )


def _configured_base_url() -> str:
    """Return ENGAGE_PUBLIC_BASE_URL without spaces and trailing slashes, or an empty string."""
    return str(getattr(settings, "ENGAGE_PUBLIC_BASE_URL", "") or "").strip().rstrip("/")


def check_public_base_url() -> Iterator[CheckResult]:
    """Verify ENGAGE_PUBLIC_BASE_URL is the public address, not unset or the placeholder.

    Deep Linking builds every launch URL from it, so an unset or placeholder value sends
    learners to a dead address. Plain http is only a warning outside DEBUG.
    """
    base_url = _configured_base_url()
    debug: bool = getattr(settings, "DEBUG", False)
    if not base_url:
        yield fail(
            "ENGAGE_PUBLIC_BASE_URL is not set. Set it to the public HTTPS address of Engage, "
            "for example https://engage.institution.edu."
        )
    elif base_url == PLACEHOLDER_PUBLIC_BASE_URL:
        yield fail(
            f"ENGAGE_PUBLIC_BASE_URL is the placeholder {PLACEHOLDER_PUBLIC_BASE_URL}, which "
            "Deep Linking would send learners to. Set it to the public HTTPS address of Engage."
        )
    elif base_url.lower().startswith("http://") and not debug:
        hint = (
            ""
            if getattr(settings, "ENGAGE_INSECURE_LOCAL", False)
            else " Set ENGAGE_INSECURE_LOCAL=1 only for plain-http local testing."
        )
        problem = "ENGAGE_PUBLIC_BASE_URL uses http://, which the LMS may refuse for Deep Linking"
        advice = f"Use https:// in production.{hint}"
        yield warn(f"{problem}. {advice}", command=f"{problem} ({base_url}). {advice}")
    else:
        yield ok(
            "ENGAGE_PUBLIC_BASE_URL is set.", command=f"ENGAGE_PUBLIC_BASE_URL is set ({base_url})."
        )


def check_campus_time_zone() -> Iterator[CheckResult]:
    """Report the campus time zone, and warn when nobody set it and events are mostly elsewhere.

    Reports, badges, officer seats and renewals change day at midnight in this zone. A new
    event starts with the browser's zone, so the most common one shows where the campus is.
    An operator who sets UTC has chosen it, so there is nothing to warn about.
    """
    if settings.ENGAGE_TIME_ZONE:
        yield info(f"The campus time zone is {settings.ENGAGE_TIME_ZONE}.")
        return
    yield info("ENGAGE_TIME_ZONE is not set, so the campus time zone is UTC.")
    try:
        usual = (
            Event.objects.order_by()
            .values_list("timezone")
            .annotate(events=Count("pk"))
            .order_by("-events", "timezone")
            .first()
        )
    except DatabaseError as exc:
        yield warn(
            "Engage could not read the time zones of events.",
            command=f"Could not read the time zones of events: {exc}",
        )
        return
    if usual is not None and usual[0] not in _UTC_NAMES:
        yield warn(
            f"The most common event time zone is {usual[0]}, but ENGAGE_TIME_ZONE is not set. "
            "Reports, badges, officer seats and renewals change day at midnight UTC. "
            "Set ENGAGE_TIME_ZONE to the campus time zone, or to UTC to keep it."
        )


def check_imports() -> Iterator[CheckResult]:
    """Warn when imported data about people is kept very long, and say when it earns badges."""
    if settings.ENGAGE_IMPORT_RETENTION_DAYS > _LONG_IMPORT_RETENTION_DAYS:
        yield warn(
            "ENGAGE_IMPORT_RETENTION_DAYS keeps the rows of import files for more than a year. "
            "They hold names and addresses, so set it lower."
        )
    if settings.ENGAGE_IMPORT_UNCLAIMED_DAYS > _LONG_UNCLAIMED_DAYS:
        yield warn(
            "ENGAGE_IMPORT_UNCLAIMED_DAYS keeps imported accounts that nobody signed in to for "
            "more than ten years. Set it lower."
        )
    if settings.ENGAGE_IMPORT_COUNTS_FOR_BADGES:
        yield info(
            "ENGAGE_IMPORT_COUNTS_FOR_BADGES is on: imported history earns badges for the time "
            "before the import."
        )


def check_insecure_local() -> Iterator[CheckResult]:
    """Warn when ENGAGE_INSECURE_LOCAL disables the Secure cookie flag."""
    if getattr(settings, "ENGAGE_INSECURE_LOCAL", False):
        yield warn(
            "ENGAGE_INSECURE_LOCAL is on: session, CSRF, and LTI cookies omit the Secure "
            "flag over plain http://. Use only for local testing, never in production."
        )


def check_debug_exposed() -> Iterator[CheckResult]:
    """Warn when debug mode is on and Engage has an address that other machines can reach.

    ``local.openedx.io`` and its subdomains resolve to loopback and serve ``tutor dev``, so they
    count as local. A private address does not: the whole network can reach it. An unset or
    placeholder address already fails in check_public_base_url.
    """
    base_url = _configured_base_url()
    if not settings.DEBUG or not base_url or base_url == PLACEHOLDER_PUBLIC_BASE_URL:
        return
    host = (urlparse(base_url).hostname or "").rstrip(".")
    if is_loopback_host(host) or f".{host}".endswith((".localhost", ".local.openedx.io")):
        return
    # Settings attribute, then the variable that the operator set.
    switches = (
        ("ENABLE_FAKE_OAUTH", "ENGAGE_TEST_FAKE_OAUTH"),
        ("ENABLE_FAKE_LMS", "ENGAGE_TEST_FAKE_LMS"),
        ("ENABLE_FAKE_CANVAS", "ENGAGE_TEST_FAKE_CANVAS"),
        ("ENABLE_FAKE_SSO", "ENGAGE_TEST_FAKE_SSO"),
        ("ENGAGE_DEMO_MODE", "ENGAGE_DEMO_MODE"),
    )
    enabled = [name for attribute, name in switches if getattr(settings, attribute, False)]
    also = (
        f" Also remove {', '.join(enabled)}: for testing only, and Engage does not start with "
        "them once debug mode is off."
        if enabled
        else ""
    )
    problem = "DJANGO_DEBUG is on, but ENGAGE_PUBLIC_BASE_URL is not a local address"
    advice = (
        "Error pages show code and settings to visitors, and cookies omit the Secure flag. "
        f"Set DJANGO_DEBUG=0.{also}"
    )
    yield warn(f"{problem}. {advice}", command=f"{problem} ({base_url}). {advice}")


def check_dynamic_registration() -> Iterator[CheckResult]:
    """Verify LTI Dynamic Registration can build the URLs it sends to a platform.

    An unset or placeholder ENGAGE_PUBLIC_BASE_URL is already a failure above, so it is not
    reported twice. A plain-http address outside DEBUG is a warning there but makes
    registration unavailable, because platforms need https redirect and JWKS URLs. The
    private-host override lifts the SSRF guard, so it is always called out.
    """
    if getattr(settings, "ENGAGE_DR_ALLOW_PRIVATE_HOSTS", False):
        yield warn(
            "ENGAGE_DR_ALLOW_PRIVATE_HOSTS is on, so Dynamic Registration will contact "
            "loopback and private addresses. Use it for development only."
        )
    base_url = _configured_base_url()
    if not base_url or base_url == PLACEHOLDER_PUBLIC_BASE_URL:
        return
    try:
        public_base_url()
    except PublicUrlNotConfiguredError as exc:
        # The error is one of Engage's own fixed sentences about the setting.
        yield warn(
            f"LTI Dynamic Registration is unavailable: {exc} Set it to the public HTTPS "
            "address of Engage."
        )
    else:
        yield ok(
            "LTI Dynamic Registration is available.",
            command=f"LTI Dynamic Registration will register {base_url}/lti/ URLs.",
        )


def tool_key_problem() -> tuple[str, str]:
    """Say why Engage cannot sign with its LTI tool key, without printing the key.

    Returns:
        The problem and what to do about it, for the page and for the command line. Both are empty
        when signing works.
    """
    try:
        # A space never occurs in a Fernet token, so this matches PEM text only.
        if ToolKey.objects.filter(private_key_encrypted__contains="PRIVATE KEY").exists():
            problem = (
                "an LTI tool key is stored without encryption. Run 'engage_rotate_tool_key' "
                "to replace it."
            )
            return problem, problem
        signing_key(get_active_tool_key())
    except UnreadableToolKeyError as exc:
        page = (
            "the LTI tool key cannot be decrypted with ENGAGE_SECRETS_KEY. Restore the key that "
            "encrypted it, or run engage_rotate_tool_key to replace it."
        )
        return page, str(exc)
    except MissingToolKeyError:
        problem = "no active LTI tool signing key is configured."
        return problem, problem
    except DatabaseError:
        problem = "the LTI tool key cannot be read. Apply the database migrations first."
        return problem, problem
    return "", ""


def check_tool_key() -> Iterator[CheckResult]:
    """Verify that an active LTI tool key exists, is encrypted and can be decrypted.

    Without one, /lti/jwks/ publishes no keys and Deep Linking cannot sign its responses.
    """
    page, command = tool_key_problem()
    if not page:
        yield ok("An active LTI tool key exists and can sign.")
    elif not ToolKey.objects.filter(is_active=True).exists():
        yield fail(
            "No active LTI tool key: /lti/jwks/ publishes no keys and Deep Linking cannot "
            "sign responses. Run 'engage_rotate_tool_key --if-missing'."
        )
    else:
        yield fail(f"LTI signing: {page}", command=f"LTI signing: {command}")


def check_proxy_ssl() -> Iterator[CheckResult]:
    """Verify reverse proxy SSL header configuration.

    The header only matters behind a TLS-terminating proxy. A DEBUG install on plain http has
    none (the dev stack publishes runserver directly), so an unset header is expected there and
    is not a warning. Every other install with the header unset still warns.
    """
    header = getattr(settings, "SECURE_PROXY_SSL_HEADER", None)
    if header is not None:
        yield ok("SECURE_PROXY_SSL_HEADER is configured.")
        return
    debug: bool = getattr(settings, "DEBUG", False)
    if debug and _configured_base_url().lower().startswith("http://"):
        yield ok("SECURE_PROXY_SSL_HEADER is unset; DEBUG on plain http has no TLS proxy.")
        return
    yield warn(
        "SECURE_PROXY_SSL_HEADER is None (ENGAGE_TRUST_PROXY off); "
        "reverse proxy deployments must set ENGAGE_TRUST_PROXY=1."
    )
