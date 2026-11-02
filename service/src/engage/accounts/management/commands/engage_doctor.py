"""Operational health and readiness doctor command."""

from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from engage.connectors.adapters import get_adapter
from engage.connectors.models import Connector, SyncJob
from engage.identity.models import LoginProvider
from engage.lti.models import LTIRegistration

_INSECURE_SECRET_KEYS: frozenset[str] = frozenset(
    {
        "",
        "CHANGE_ME",
        "CHANGE_ME_generate_a_long_random_value",
        "local-development-only",
        "dev-only-insecure-secret-key-change-me",
    }
)


class Command(BaseCommand):
    """Run operational health and readiness diagnostics for Engage."""

    help = "Run operational readiness and configuration diagnostics."

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize diagnostic counters."""
        super().__init__(*args, **kwargs)
        self.ok_count: int = 0
        self.warn_count: int = 0
        self.fail_count: int = 0

    def add_arguments(self, parser: CommandParser) -> None:
        """Register CLI options for strict mode and network probe bypass.

        Args:
            parser: Command line argument parser.
        """
        parser.add_argument(
            "--strict",
            action="store_true",
            default=False,
            help="Exit with code 1 if any warning or failure is found.",
        )
        parser.add_argument(
            "--skip-network",
            action="store_true",
            default=False,
            help="Skip external HTTP reachability probes.",
        )

    def _ok(self, message: str) -> None:
        """Record and log a successful diagnostic check.

        Args:
            message: Informational description of the passing check.
        """
        self.ok_count += 1
        self.stdout.write(f"{self.style.SUCCESS('[OK]  ')} {message}")

    def _warn(self, message: str) -> None:
        """Record and log a diagnostic warning.

        Args:
            message: Warning description of suboptimal configuration.
        """
        self.warn_count += 1
        self.stdout.write(f"{self.style.WARNING('[WARN]')} {message}")

    def _fail(self, message: str) -> None:
        """Record and log a fatal diagnostic check failure.

        Args:
            message: Failure description of invalid or missing configuration.
        """
        self.fail_count += 1
        self.stdout.write(f"{self.style.ERROR('[FAIL]')} {message}")

    def check_secret_key(self) -> None:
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
                self._warn(
                    "SECRET_KEY uses an insecure dev key with DEBUG=True; "
                    "use a strong secret in production."
                )
            else:
                self._ok("SECRET_KEY is configured.")
        else:
            if is_insecure:
                self._fail(
                    "SECRET_KEY is insecure or unset while DEBUG=False; "
                    "a secure secret must be configured."
                )
            elif len(secret_key) < 32:
                self._warn(
                    "SECRET_KEY is shorter than 32 characters; "
                    "use a high-entropy secret in production."
                )
            else:
                self._ok("SECRET_KEY is configured securely.")

    def _is_postgres_superuser(self) -> bool:
        """Check if the current PostgreSQL database user has superuser privileges.

        Returns:
            True if current_user has rolsuper, False otherwise.
        """
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user;")
            row = cursor.fetchone()
            return bool(row and row[0])

    def check_database(self) -> None:
        """Validate database connectivity and role privileges."""
        try:
            connection.ensure_connection()
        except Exception as exc:
            self._fail(f"Database connectivity failed: {exc}")
            return

        if connection.vendor == "postgresql":
            try:
                if self._is_postgres_superuser():
                    self._warn(
                        "Database connected as superuser; use a least-privilege "
                        "application role in production."
                    )
                else:
                    self._ok("Database connected with least-privilege role.")
            except Exception as exc:
                self._warn(f"Could not verify PostgreSQL superuser status: {exc}")
        else:
            self._ok(f"Database connected ({connection.vendor}).")

    def check_migrations(self) -> None:
        """Verify that all database migrations are applied."""
        try:
            executor = MigrationExecutor(connection)
            leaf_nodes = executor.loader.graph.leaf_nodes()
            plan = executor.migration_plan(leaf_nodes)
            if plan:
                unapplied = [
                    f"{migration.app_label}.{migration.name}" for migration, _backwards in plan
                ]
                self._fail(
                    f"Unapplied database migrations detected ({len(unapplied)}): "
                    f"{', '.join(unapplied)}"
                )
            else:
                self._ok("All database migrations are applied.")
        except Exception as exc:
            self._fail(f"Migration check failed: {exc}")

    def check_staticfiles(self) -> None:
        """Validate staticfiles directory and manifest in production."""
        debug: bool = getattr(settings, "DEBUG", False)
        if debug:
            self._ok("Static files manifest check skipped (DEBUG=True).")
            return

        if getattr(settings, "STATIC_STORAGE_BACKEND", "") == "s3":
            self._ok("Static files check skipped (STATIC_STORAGE_BACKEND=s3).")
            return

        static_root = getattr(settings, "STATIC_ROOT", None)
        if not static_root or not os.path.isdir(str(static_root)):
            self._fail(f"STATIC_ROOT directory does not exist: {static_root}")
            return

        manifest_path = os.path.join(str(static_root), "staticfiles.json")
        if not os.path.isfile(manifest_path):
            self._fail(
                f"Staticfiles manifest missing at {manifest_path}; "
                "run 'collectstatic' before running in production."
            )
        else:
            self._ok(f"Static files manifest found at {manifest_path}.")

    def _probe_reachability(self, url: str, label: str, *, is_jwks: bool = False) -> None:
        """Probe an external HTTP(S) endpoint with a short timeout.

        Args:
            url: Target URL to probe.
            label: Descriptive label for the endpoint.
            is_jwks: Whether this probe is for a JWKS endpoint requiring HTTP 200.
        """
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Engage-Doctor/1.0"},
                method="GET",
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=3.0) as resp:
                status_code: int = getattr(resp, "status", None) or resp.getcode()
            self._ok(f"{label} reachable ({url}) [status {status_code}].")
        except urllib.error.HTTPError as exc:
            code = exc.code
            if is_jwks:
                self._warn(f"{label} returned HTTP {code} at {url}.")
            else:
                if (200 <= code < 400) or code in {401, 403, 405}:
                    self._ok(f"{label} reachable ({url}) [status {code}].")
                else:
                    self._warn(f"{label} returned HTTP {code} at {url}.")
        except Exception as exc:
            self._warn(f"{label} unreachable at {url} ({exc}).")

    def check_login_providers_and_lti(self, skip_network: bool) -> None:
        """Validate LoginProvider, LTI, and Connector configuration and health.

        Args:
            skip_network: Whether to bypass network reachability probes.
        """
        providers = list(LoginProvider.objects.filter(enabled=True))
        registrations = list(LTIRegistration.objects.filter(enabled=True))
        connectors = list(Connector.objects.filter(enabled=True).select_related("login_provider"))

        if not providers and not registrations:
            self._warn("No enabled login providers or LTI tools are configured.")

        for provider in providers:
            env_name = provider.client_secret_env
            secret_value = os.environ.get(env_name, "").strip() if env_name else ""
            if not env_name or not secret_value:
                self._fail(
                    f"LoginProvider '{provider.name}' ({provider.pk}): "
                    f"missing or empty environment secret '{env_name}'."
                )
            else:
                self._ok(
                    f"LoginProvider '{provider.name}': secret found in environment '{env_name}'."
                )

            probe_url = provider.internal_base_url or provider.base_url
            if not skip_network and probe_url:
                self._probe_reachability(
                    probe_url,
                    label=f"LoginProvider '{provider.name}' endpoint",
                    is_jwks=False,
                )

        for reg in registrations:
            if not skip_network:
                jwks_url = reg.trusted_internal_jwks_url or reg.platform_jwks_url
                if jwks_url:
                    self._probe_reachability(
                        jwks_url,
                        label=f"LTIRegistration '{reg}' JWKS endpoint",
                        is_jwks=True,
                    )

        for connector in connectors:
            env_name = connector.client_secret_env
            secret_value = os.environ.get(env_name, "").strip() if env_name else ""
            if not env_name or not secret_value:
                self._fail(
                    f"Connector '{connector.name}' ({connector.pk}): "
                    f"missing or empty environment secret '{env_name}'."
                )
            else:
                self._ok(f"Connector '{connector.name}': secret found in environment '{env_name}'.")

            if (
                connector.login_provider_id is not None
                and connector.client_id == connector.login_provider.client_id
            ):
                self._warn(
                    f"Connector '{connector.name}' uses the same client_id as its "
                    f"LoginProvider '{connector.login_provider.name}'; "
                    "use separate client credentials for connector and login."
                )

            if not skip_network:
                try:
                    adapter = get_adapter(connector)
                    findings = adapter.check()
                    if findings:
                        for finding in findings:
                            self._warn(f"Connector '{connector.name}' check finding: {finding}")
                    else:
                        self._ok(f"Connector '{connector.name}' upstream probe passed.")
                except Exception as exc:
                    self._warn(f"Connector '{connector.name}' upstream probe failed: {exc}")

            now = timezone.now()
            threshold = 2 * connector.sync_interval
            # Age a job from when it became due, so a retry parked by backoff is not a false alarm.
            oldest_due = (
                SyncJob.objects.filter(
                    connector=connector,
                    status=SyncJob.Status.QUEUED,
                    not_before__lte=now,
                )
                .order_by("not_before")
                .first()
            )
            if oldest_due:
                age = now - oldest_due.not_before
                if age > threshold:
                    self._warn(
                        f"Connector '{connector.name}': oldest due SyncJob ({oldest_due.id}) "
                        f"has waited longer than 2 * sync_interval ({age} > {threshold}); "
                        "sync worker not running."
                    )
                else:
                    self._ok(f"Connector '{connector.name}': job queue healthy.")
            else:
                self._ok(f"Connector '{connector.name}': job queue healthy.")

            stale_running = (
                SyncJob.objects.filter(
                    connector=connector,
                    status=SyncJob.Status.RUNNING,
                    claimed_at__lte=now - threshold,
                )
                .order_by("claimed_at")
                .first()
            )
            if stale_running:
                claimed = stale_running.claimed_at or stale_running.created_at
                age = now - claimed
                self._warn(
                    f"Connector '{connector.name}': stale RUNNING SyncJob ({stale_running.id}) "
                    f"claimed longer than 2 * sync_interval ({age} > {threshold}); "
                    "sync worker may have crashed."
                )

    def check_proxy_ssl(self) -> None:
        """Verify reverse proxy SSL header configuration."""
        header = getattr(settings, "SECURE_PROXY_SSL_HEADER", None)
        if header is None:
            self._warn(
                "SECURE_PROXY_SSL_HEADER is None (ENGAGE_TRUST_PROXY off); "
                "reverse proxy deployments must set ENGAGE_TRUST_PROXY=1."
            )
        else:
            self._ok("SECURE_PROXY_SSL_HEADER is configured.")

    def handle(self, *args: Any, **options: Any) -> None:
        """Execute doctor diagnostic suite and evaluate exit conditions.

        Args:
            *args: Positional command arguments.
            **options: Named options passed via CLI flags.
        """
        strict: bool = bool(options.get("strict", False))
        skip_network: bool = bool(options.get("skip_network", False))

        self.stdout.write("Running Engage operational doctor diagnostics...")
        self.check_secret_key()
        self.check_database()
        self.check_migrations()
        self.check_staticfiles()
        self.check_login_providers_and_lti(skip_network=skip_network)
        self.check_proxy_ssl()

        self.stdout.write(
            f"\nDoctor diagnostics complete: "
            f"{self.ok_count} passed, {self.warn_count} warnings, {self.fail_count} failures."
        )

        if self.fail_count > 0:
            raise CommandError(f"Doctor diagnostics found {self.fail_count} failure(s).")
        if strict and self.warn_count > 0:
            sys.exit(1)
