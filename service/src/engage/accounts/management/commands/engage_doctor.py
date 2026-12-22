"""Operational health and readiness doctor command."""

from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request
from http.client import HTTPMessage
from typing import IO, Any
from urllib.parse import urlparse

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Count, OuterRef, Q, Subquery
from django.utils import timezone
from requests.utils import get_environ_proxies, select_proxy

from engage.connectors.adapters import get_adapter
from engage.connectors.models import Connector, SyncJob
from engage.events.models import Event
from engage.http_guard import GuardError, parse_target
from engage.identity.adapters import get_adapter as get_login_adapter
from engage.identity.models import LoginProvider, is_loopback_host
from engage.identity.saml import build_sp_urls
from engage.lti.models import LTIRegistration, ToolKey
from engage.lti.services import PublicUrlNotConfiguredError, public_base_url
from engage.lti.tool_keys import (
    MissingToolKeyError,
    UnreadableToolKeyError,
    get_active_tool_key,
    signing_key,
)
from engage.project.cache_health import DATABASE_CACHE_BACKEND, database_cache_status
from engage.secret_store import SecretStoreError, decrypt, key_problem

_INSECURE_SECRET_KEYS: frozenset[str] = frozenset(
    {
        "",
        "CHANGE_ME",
        "CHANGE_ME_generate_a_long_random_value",
        "local-development-only",
        "dev-only-insecure-secret-key-change-me",
    }
)


# A sync job is treated as repeatedly failing once it has been attempted this many times.
REPEATED_FAILURE_ATTEMPTS = 3
# How many failing courses the job-queue warning names in full.
FAILING_JOBS_SHOWN = 5
# The development default for ENGAGE_PUBLIC_BASE_URL. A launch URL built from it is dead.
PLACEHOLDER_PUBLIC_BASE_URL = "http://testserver"
FILE_BASED_CACHE_BACKEND = "django.core.cache.backends.filebased.FileBasedCache"
# Names an event may carry for UTC. None of them says that the campus is in another zone.
_UTC_NAMES = frozenset({"UTC", "Etc/UTC", "GMT", "Etc/GMT"})


def _exception_label(exc: Exception) -> str:
    """Describe an unexpected exception without its text, which can hold a request header.

    Args:
        exc: The exception.

    Returns:
        The text of a database error, which names the server and the role. For anything else the
        class name, taken from the cause when urllib wrapped one (``ConnectionRefusedError``).
    """
    if isinstance(exc, DatabaseError):
        return str(exc)
    reason = getattr(exc, "reason", None)
    return type(reason if isinstance(reason, BaseException) else exc).__name__


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Return a 3xx response to the caller instead of following it.

    The probe checks the URL it was given. An LMS root often redirects to its public name, which
    may not resolve from the Engage container, so following the redirect would report a
    reachable LMS as unreachable.
    """

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        """Decline every redirect, so urllib raises HTTPError with the 3xx status.

        Args:
            req: The request that was redirected.
            fp: The response body stream.
            code: The 3xx status code.
            msg: The reason phrase.
            headers: The response headers.
            newurl: The redirect target, which is never requested.

        Returns:
            None, always.
        """
        return None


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

    def _info(self, message: str) -> None:
        """Print an informational note. It is never counted as a warning or a failure.

        Args:
            message: Note about a trade-off the operator should know, not a problem to fix.
        """
        self.stdout.write(f"[INFO] {message}")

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

    def check_database(self) -> bool:
        """Validate database connectivity and role privileges.

        Returns:
            True when the database accepts connections, so the checks that read it can run.
        """
        try:
            connection.ensure_connection()
        except Exception as exc:
            self._fail(f"Database connectivity failed: {_exception_label(exc)}")
            return False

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
                self._warn(f"Could not verify PostgreSQL superuser status: {_exception_label(exc)}")
        else:
            self._ok(f"Database connected ({connection.vendor}).")
        return True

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
            self._fail(f"Migration check failed: {_exception_label(exc)}")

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

        Any HTTP response, including a 3xx, shows the endpoint is reachable. Redirects are not
        followed, so the probe only ever requests the URL it was given.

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
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                _NoRedirectHandler(),
            )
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
            self._warn(f"{label} unreachable at {url} ({_exception_label(exc)}).")

    def _check_stored_secret(
        self, label: str, env_name: str, source: str, secret: str, stored: str = ""
    ) -> None:
        """Report whether a row's client secret is available, without printing it.

        Args:
            label: Row description for the message.
            env_name: Environment variable the row names, possibly blank.
            source: ``secret_source`` of the row.
            secret: The resolved secret; only its presence is used.
            stored: The stored encrypted value, only to know whether one exists.
        """
        if source == "blocked":
            self._fail(
                f"{label}: '{env_name}' is one of Engage's own settings, so it is not used as "
                "this secret. Put the secret in its own variable and name that one."
            )
        elif source == "none":
            hint = f" '{env_name}'" if env_name else ""
            self._fail(f"{label}: missing or empty environment secret{hint} and no stored secret.")
        elif not secret.strip():
            self._fail(
                f"{label}: the stored secret cannot be decrypted with ENGAGE_SECRETS_KEY "
                "(wrong or missing key)."
            )
        elif source == "environment":
            self._ok(f"{label}: secret found in environment '{env_name}'.")
            if stored:
                self._warn(
                    f"{label}: a stored secret also exists but the environment variable wins, "
                    "so a Moodle rotation push would be ignored until the variable is removed."
                )
        else:
            self._ok(f"{label}: secret found in the database (encrypted).")

    def check_secrets_key(self) -> None:
        """Validate ENGAGE_SECRETS_KEY, which check-in, LTI signing and the Moodle wizard need.

        A missing key fails rather than warns: each new event stores its check-in PIN under the key,
        so check-in stops working until it is set. The check reads no database.
        """
        problem = key_problem()
        if problem is None:
            self._ok("ENGAGE_SECRETS_KEY is valid.")
            return
        self._fail(
            f"{problem.detail} Event check-in, LTI signing and the Moodle connect wizard need a "
            "valid key. "
            "Generate one with: python -c 'from cryptography.fernet import Fernet; "
            "print(Fernet.generate_key().decode())'"
        )

    def _check_oidc_login_provider(self, provider: LoginProvider, *, skip_network: bool) -> None:
        """Validate an enabled OIDC LoginProvider's URLs, credentials, scopes, and discovery.

        Args:
            provider: Enabled OIDC LoginProvider instance.
            skip_network: Whether to skip probing the discovery endpoint.
        """
        label = f"LoginProvider '{provider.name}' ({provider.pk})"
        try:
            get_login_adapter(provider)
        except ValueError:
            self._fail(f"LoginProvider '{provider.name}' has an unsupported login provider kind.")
            return

        if not provider.issuer.strip():
            self._fail(f"{label}: OIDC issuer URL is empty.")
        if not provider.client_id.strip():
            self._fail(f"{label}: OIDC client_id is empty.")

        urls_valid = True
        for field_label, url in (
            ("issuer", provider.issuer),
            ("discovery_url", provider.discovery_url),
        ):
            if not url:
                continue
            try:
                target = parse_target(url, allow_http=True)
            except GuardError:
                self._fail(f"{label}: invalid OIDC {field_label} URL.")
                urls_valid = False
                continue
            if target.scheme == "http" and not (settings.DEBUG or is_loopback_host(target.host)):
                self._fail(
                    f"{label}: OIDC {field_label} must use https:// outside local development."
                )
                urls_valid = False

        if provider.client_secret_env or provider.client_secret_encrypted:
            self._check_stored_secret(
                label,
                provider.client_secret_env,
                provider.secret_source,
                provider.client_secret,
                provider.client_secret_encrypted,
            )
        else:
            self._warn(
                f"{label}: no client secret configured (valid only for public PKCE OIDC clients)."
            )

        if provider.scopes.strip() and "openid" not in provider.scopes.split():
            self._warn(f"{label}: scopes '{provider.scopes}' missing 'openid'.")

        if not skip_network and urls_valid and provider.issuer.strip():
            probe_url = (
                provider.discovery_url
                or f"{provider.issuer.rstrip('/')}/.well-known/openid-configuration"
            )
            self._probe_reachability(
                probe_url,
                label=f"LoginProvider '{provider.name}' OIDC discovery",
                is_jwks=False,
            )

    def _check_saml_login_provider(self, provider: LoginProvider) -> None:
        """Validate an enabled SAML 2.0 LoginProvider's config, certificates, keys, and URLs.

        Args:
            provider: Enabled SAML LoginProvider instance.
        """
        label = f"LoginProvider '{provider.name}' ({provider.pk})"
        try:
            config = provider.saml_config
        except ObjectDoesNotExist:
            self._fail(f"{label}: missing SAMLProviderConfig.")
            return

        if not config.idp_entity_id.strip():
            self._fail(f"{label}: SAML idp_entity_id is empty.")

        if not config.idp_sso_url.strip():
            self._fail(f"{label}: SAML idp_sso_url is empty.")
        else:
            try:
                target = parse_target(config.idp_sso_url, allow_http=True)
            except GuardError:
                self._fail(f"{label}: invalid SAML idp_sso_url.")
            else:
                if target.scheme == "http" and not (
                    settings.DEBUG or is_loopback_host(target.host)
                ):
                    self._fail(
                        f"{label}: SAML idp_sso_url must use https:// outside local development."
                    )

        if not (config.want_assertions_signed or config.want_response_signed):
            self._fail(
                f"{label}: at least one of want_assertions_signed or want_response_signed must "
                "be enabled."
            )

        now = timezone.now()
        if not config.idp_x509_cert_pem.strip():
            self._fail(f"{label}: missing primary IdP X.509 certificate.")
        else:
            try:
                cert = x509.load_pem_x509_certificate(config.idp_x509_cert_pem.encode("utf-8"))
            except Exception:
                self._fail(f"{label}: invalid primary IdP X.509 certificate PEM.")
            else:
                if cert.not_valid_after_utc <= now:
                    self._fail(f"{label}: primary IdP X.509 certificate has expired.")
                elif cert.not_valid_before_utc > now:
                    self._fail(f"{label}: primary IdP X.509 certificate is not yet valid.")
                else:
                    self._ok(f"{label}: primary IdP X.509 certificate is valid.")

        if config.idp_x509_cert_rollover_pem.strip():
            try:
                rollover = x509.load_pem_x509_certificate(
                    config.idp_x509_cert_rollover_pem.encode("utf-8")
                )
            except Exception:
                self._fail(f"{label}: invalid rollover IdP X.509 certificate PEM.")
            else:
                if rollover.not_valid_after_utc <= now:
                    self._warn(f"{label}: rollover IdP X.509 certificate has expired.")
                elif rollover.not_valid_before_utc > now:
                    self._warn(f"{label}: rollover IdP X.509 certificate is not yet valid.")

        if config.sp_private_key_encrypted:
            try:
                decrypt(config.sp_private_key_encrypted)
            except SecretStoreError:
                self._fail(
                    f"{label}: stored SAML SP private key cannot be decrypted with "
                    "ENGAGE_SECRETS_KEY."
                )

        if config.authn_requests_signed:
            sp_cert: x509.Certificate | None = None
            if not config.sp_x509_cert_pem.strip():
                self._fail(f"{label}: SAML authn_requests_signed requires sp_x509_cert_pem.")
            else:
                try:
                    sp_cert = x509.load_pem_x509_certificate(
                        config.sp_x509_cert_pem.encode("utf-8")
                    )
                except Exception:
                    self._fail(f"{label}: invalid SAML sp_x509_cert_pem.")
                else:
                    if sp_cert.not_valid_after_utc <= now:
                        self._fail(f"{label}: SAML SP X.509 certificate has expired.")
                    elif sp_cert.not_valid_before_utc > now:
                        self._fail(f"{label}: SAML SP X.509 certificate is not yet valid.")

            sp_key_pem = config.resolve_sp_private_key().strip()
            if not sp_key_pem:
                self._fail(f"{label}: SAML authn_requests_signed requires a resolvable SP key.")
            else:
                try:
                    sp_key = serialization.load_pem_private_key(
                        sp_key_pem.encode("utf-8"), password=None
                    )
                except Exception:
                    self._fail(f"{label}: SAML SP private key is not a valid PEM key.")
                else:
                    if not isinstance(sp_key, (rsa.RSAPrivateKey, ec.EllipticCurvePrivateKey)):
                        self._fail(f"{label}: SAML SP private key must use RSA or ECDSA.")
                    elif sp_cert is not None:
                        cert_spki = sp_cert.public_key().public_bytes(
                            serialization.Encoding.DER,
                            serialization.PublicFormat.SubjectPublicKeyInfo,
                        )
                        key_spki = sp_key.public_key().public_bytes(
                            serialization.Encoding.DER,
                            serialization.PublicFormat.SubjectPublicKeyInfo,
                        )
                        if cert_spki != key_spki:
                            self._fail(
                                f"{label}: SAML SP certificate does not match SP private key."
                            )

        try:
            sp_entity_id, acs_url = build_sp_urls(config)
        except PublicUrlNotConfiguredError as exc:
            self._fail(f"{label}: SAML SP URLs unavailable ({exc}).")
        else:
            self._ok(f"{label}: SAML SP configured (entityID={sp_entity_id}, acs={acs_url}).")

    def check_login_providers_and_lti(self, skip_network: bool) -> None:
        """Validate LoginProvider, LTI, and Connector configuration and health.

        Args:
            skip_network: Whether to bypass network reachability probes.
        """
        providers = list(LoginProvider.objects.filter(enabled=True))
        registrations = list(LTIRegistration.objects.filter(enabled=True))
        connectors = list(
            Connector.objects.filter(enabled=True).select_related("login_provider", "registration")
        )

        if not providers and not registrations:
            self._warn("No enabled login providers or LTI tools are configured.")

        for provider in providers:
            if provider.kind == "saml":
                self._check_saml_login_provider(provider)
                continue

            if provider.kind == "oidc":
                self._check_oidc_login_provider(provider, skip_network=skip_network)
                continue

            try:
                get_login_adapter(provider)
            except ValueError:
                self._fail(
                    f"LoginProvider '{provider.name}' has an unsupported login provider kind."
                )
            self._check_stored_secret(
                f"LoginProvider '{provider.name}' ({provider.pk})",
                provider.client_secret_env,
                provider.secret_source,
                provider.client_secret,
                provider.client_secret_encrypted,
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
            if connector.kind == Connector.Kind.LTI_NRPS:
                conn_reg: LTIRegistration | None = connector.registration
                if conn_reg is None:
                    self._fail(
                        f"Connector '{connector.name}' ({connector.pk}): missing LTI registration."
                    )
                elif not conn_reg.enabled:
                    self._warn(
                        f"Connector '{connector.name}' ({connector.pk}): "
                        f"LTI registration '{conn_reg}' is disabled."
                    )
                elif not (
                    isinstance(conn_reg.auth_token_url, str) and conn_reg.auth_token_url.strip()
                ):
                    self._fail(
                        f"Connector '{connector.name}' ({connector.pk}): "
                        "LTI registration has no auth_token_url."
                    )
                else:
                    tool_key_problem = self._tool_key_problem()
                    if tool_key_problem:
                        self._fail(
                            f"Connector '{connector.name}' ({connector.pk}): {tool_key_problem}"
                        )
                    else:
                        self._ok(
                            f"Connector '{connector.name}': "
                            "LTI Advantage signing key and token URL configured."
                        )
            else:
                self._check_stored_secret(
                    f"Connector '{connector.name}' ({connector.pk})",
                    connector.client_secret_env,
                    connector.secret_source,
                    connector.client_secret,
                    connector.client_secret_encrypted,
                )
                self._check_connector_route(connector)

            connector_provider = connector.login_provider
            if (
                connector_provider is not None
                and connector.client_id
                and connector.client_id == connector_provider.client_id
            ):
                self._warn(
                    f"Connector '{connector.name}' uses the same client_id as its "
                    f"LoginProvider '{connector_provider.name}'; "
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
                    self._warn(
                        f"Connector '{connector.name}' upstream probe failed: "
                        f"{_exception_label(exc)}"
                    )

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
            queue_healthy = True
            if oldest_due:
                age = now - oldest_due.not_before
                if age > threshold:
                    queue_healthy = False
                    self._warn(
                        f"Connector '{connector.name}': oldest due SyncJob ({oldest_due.id}) "
                        f"has waited longer than 2 * sync_interval ({age} > {threshold}); "
                        "sync worker not running."
                    )
            failing = self._repeatedly_failing_jobs(connector)
            if failing:
                queue_healthy = False
                self._warn(self._failing_jobs_message(connector, failing))
            if queue_healthy:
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

    def _check_connector_route(self, connector: Connector) -> None:
        """Warn about a connector that sends its secret unencrypted or expects a proxy.

        A private LMS address needs a lookup, so the connector's own network probe reports it.

        Args:
            connector: A connector that calls the LMS API, so not an LTI NRPS connector.
        """
        url = connector.internal_base_url or connector.base_url
        # Moodle and Canvas requests to an http:// base URL are refused, so nothing is sent.
        if (
            connector.kind == Connector.Kind.OPENEDX
            and not connector.internal_base_url
            and url.lower().startswith("http://")
        ):
            self._warn(
                f"Connector '{connector.name}': the base URL is plain http://, so the client "
                "secret and the rosters travel unencrypted. Use an https:// base URL."
            )
        # The value can hold a password, so only the variable names are printed.
        if select_proxy(url, get_environ_proxies(url)):
            self._warn(
                f"Connector '{connector.name}': HTTP_PROXY, HTTPS_PROXY or ALL_PROXY covers the "
                "LMS address, but connectors ignore proxies and connect directly. Make sure "
                "Engage can reach the LMS without the proxy, then add its host to NO_PROXY."
            )

    def _repeatedly_failing_jobs(self, connector: Connector) -> list[SyncJob]:
        """Find courses whose most recent sync job is failing.

        A course counts when its latest job (by creation time) is FAILED, or is QUEUED with an
        error code after REPEATED_FAILURE_ATTEMPTS attempts. That is a job waiting out a backoff
        it keeps losing. A superseded or skipped job, or a course that succeeded since, does not
        count.

        Args:
            connector: Connector whose courses to check.

        Returns:
            Latest failing jobs, one per course, ordered by course key.
        """
        latest_for_course = (
            SyncJob.objects.filter(connector=OuterRef("connector"), course=OuterRef("course"))
            .order_by("-created_at", "-id")
            .values("id")[:1]
        )
        retry_loop = Q(
            status=SyncJob.Status.QUEUED,
            attempts__gte=REPEATED_FAILURE_ATTEMPTS,
        ) & ~Q(error_code="")
        return list(
            SyncJob.objects.filter(connector=connector, course__isnull=False)
            .filter(id=Subquery(latest_for_course))
            .filter(Q(status=SyncJob.Status.FAILED) | retry_loop)
            .select_related("course")
            .order_by("course__external_id")
        )

    def _failing_jobs_message(self, connector: Connector, jobs: list[SyncJob]) -> str:
        """Describe the courses whose sync keeps failing.

        Args:
            connector: Connector the jobs belong to.
            jobs: Repeatedly failing jobs from _repeatedly_failing_jobs.

        Returns:
            One warning line naming up to FAILING_JOBS_SHOWN courses with status, attempts and the
            stored error code and detail.
        """
        described = []
        for job in jobs[:FAILING_JOBS_SHOWN]:
            course_key = job.course.external_id if job.course else "unknown course"
            detail = f": {job.error_detail}" if job.error_detail else ""
            described.append(
                f"{course_key} ({job.status}, {job.attempts} attempts, "
                f"error {job.error_code or 'none'}{detail})"
            )
        more = len(jobs) - FAILING_JOBS_SHOWN
        suffix = f"; and {more} more" if more > 0 else ""
        return (
            f"Connector '{connector.name}': {len(jobs)} course(s) failing repeatedly "
            "(latest sync job failed, or is backing off after "
            f"{REPEATED_FAILURE_ATTEMPTS}+ attempts): " + "; ".join(described) + suffix + "."
        )

    def check_cache_table(self) -> None:
        """Verify the DatabaseCache table exists when DatabaseCache is the default cache.

        Until the table exists, every cache read and write raises. Rate limits and API throttles
        fail open, but other cache users do not, so a missing table is a failure.
        """
        try:
            status = database_cache_status()
        except Exception as exc:
            self._fail(f"DatabaseCache table check failed: {_exception_label(exc)}")
            return
        if status is None:
            return
        if status["present"]:
            self._ok(f"DatabaseCache table '{status['table']}' exists.")
            return
        self._fail(
            f"DatabaseCache table '{status['table']}' is missing; cache reads and writes fail "
            "until it exists. Run: manage.py createcachetable"
        )

    def check_rate_limit_cache(self) -> None:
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
            self._info(
                "Rate limits are approximate and global API throttles are off; "
                "configure ENGAGE_CACHE_URL (Redis) for production."
            )
        elif backend == FILE_BASED_CACHE_BACKEND:
            self._info(
                "Rate limits are approximate on FileBasedCache; "
                "configure ENGAGE_CACHE_URL (Redis) for production."
            )

    def check_public_base_url(self) -> None:
        """Verify ENGAGE_PUBLIC_BASE_URL is the public address, not unset or the placeholder.

        Deep Linking builds every launch URL from it, so an unset or placeholder value sends
        learners to a dead address. Plain http is only a warning outside DEBUG.
        """
        base_url = str(getattr(settings, "ENGAGE_PUBLIC_BASE_URL", "") or "").strip().rstrip("/")
        debug: bool = getattr(settings, "DEBUG", False)
        if not base_url:
            self._fail(
                "ENGAGE_PUBLIC_BASE_URL is not set. Set it to the public HTTPS address of Engage, "
                "for example https://engage.institution.edu."
            )
        elif base_url == PLACEHOLDER_PUBLIC_BASE_URL:
            self._fail(
                f"ENGAGE_PUBLIC_BASE_URL is the placeholder {PLACEHOLDER_PUBLIC_BASE_URL}, which "
                "Deep Linking would send learners to. Set it to the public HTTPS address of Engage."
            )
        elif base_url.lower().startswith("http://") and not debug:
            hint = (
                ""
                if getattr(settings, "ENGAGE_INSECURE_LOCAL", False)
                else " Set ENGAGE_INSECURE_LOCAL=1 only for plain-http local testing."
            )
            self._warn(
                f"ENGAGE_PUBLIC_BASE_URL uses http://, which the LMS may refuse for Deep Linking "
                f"({base_url}). Use https:// in production.{hint}"
            )
        else:
            self._ok(f"ENGAGE_PUBLIC_BASE_URL is set ({base_url}).")

    def check_campus_time_zone(self) -> None:
        """Report the campus time zone, and warn when nobody set it and events are mostly elsewhere.

        Reports, badges, officer seats and renewals change day at midnight in this zone. A new
        event starts with the browser's zone, so the most common one shows where the campus is.
        An operator who sets UTC has chosen it, so there is nothing to warn about.
        """
        if settings.ENGAGE_TIME_ZONE:
            self._info(f"The campus time zone is {settings.ENGAGE_TIME_ZONE}.")
            return
        self._info("ENGAGE_TIME_ZONE is not set, so the campus time zone is UTC.")
        try:
            usual = (
                Event.objects.order_by()
                .values_list("timezone")
                .annotate(events=Count("pk"))
                .order_by("-events", "timezone")
                .first()
            )
        except DatabaseError as exc:
            self._warn(f"Could not read the time zones of events: {exc}")
            return
        if usual is not None and usual[0] not in _UTC_NAMES:
            self._warn(
                f"The most common event time zone is {usual[0]}, but ENGAGE_TIME_ZONE is not set. "
                "Reports, badges, officer seats and renewals change day at midnight UTC. "
                "Set ENGAGE_TIME_ZONE to the campus time zone, or to UTC to keep it."
            )

    def check_insecure_local(self) -> None:
        """Warn when ENGAGE_INSECURE_LOCAL disables the Secure cookie flag."""
        if getattr(settings, "ENGAGE_INSECURE_LOCAL", False):
            self._warn(
                "ENGAGE_INSECURE_LOCAL is on: session, CSRF, and LTI cookies omit the Secure "
                "flag over plain http://. Use only for local testing, never in production."
            )

    def check_debug_exposed(self) -> None:
        """Warn when debug mode is on and Engage has an address that other machines can reach.

        ``local.openedx.io`` and its subdomains resolve to loopback and serve ``tutor dev``, so they
        count as local. A private address does not: the whole network can reach it. An unset or
        placeholder address already fails in check_public_base_url.
        """
        base_url = str(getattr(settings, "ENGAGE_PUBLIC_BASE_URL", "") or "").strip().rstrip("/")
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
        self._warn(
            f"DJANGO_DEBUG is on, but ENGAGE_PUBLIC_BASE_URL is not a local address ({base_url}). "
            "Error pages show code and settings to visitors, and cookies omit the Secure flag. "
            f"Set DJANGO_DEBUG=0.{also}"
        )

    def check_dynamic_registration(self) -> None:
        """Verify LTI Dynamic Registration can build the URLs it sends to a platform.

        An unset or placeholder ENGAGE_PUBLIC_BASE_URL is already a failure above, so it is not
        reported twice. A plain-http address outside DEBUG is a warning there but makes
        registration unavailable, because platforms need https redirect and JWKS URLs. The
        private-host override lifts the SSRF guard, so it is always called out.
        """
        if getattr(settings, "ENGAGE_DR_ALLOW_PRIVATE_HOSTS", False):
            self._warn(
                "ENGAGE_DR_ALLOW_PRIVATE_HOSTS is on, so Dynamic Registration will contact "
                "loopback and private addresses. Use it for development only."
            )
        base_url = str(getattr(settings, "ENGAGE_PUBLIC_BASE_URL", "") or "").strip().rstrip("/")
        if not base_url or base_url == PLACEHOLDER_PUBLIC_BASE_URL:
            return
        try:
            public_base_url()
        except PublicUrlNotConfiguredError as exc:
            self._warn(
                f"LTI Dynamic Registration is unavailable: {exc} Set it to the public HTTPS "
                "address of Engage."
            )
        else:
            self._ok(f"LTI Dynamic Registration will register {base_url}/lti/ URLs.")

    def _tool_key_problem(self) -> str:
        """Say why Engage cannot sign with its LTI tool key, without printing the key.

        Returns:
            The problem and what to do about it, or an empty string when signing works.
        """
        try:
            # A space never occurs in a Fernet token, so this matches PEM text only.
            if ToolKey.objects.filter(private_key_encrypted__contains="PRIVATE KEY").exists():
                return (
                    "an LTI tool key is stored without encryption. Run 'engage_rotate_tool_key' "
                    "to replace it."
                )
            signing_key(get_active_tool_key())
        except UnreadableToolKeyError as exc:
            return str(exc)
        except MissingToolKeyError:
            return "no active LTI tool signing key is configured."
        except DatabaseError:
            return "the LTI tool key cannot be read. Apply the database migrations first."
        return ""

    def check_tool_key(self) -> None:
        """Verify that an active LTI tool key exists, is encrypted and can be decrypted.

        Without one, /lti/jwks/ publishes no keys and Deep Linking cannot sign its responses.
        """
        problem = self._tool_key_problem()
        if not problem:
            self._ok("An active LTI tool key exists and can sign.")
        elif not ToolKey.objects.filter(is_active=True).exists():
            self._fail(
                "No active LTI tool key: /lti/jwks/ publishes no keys and Deep Linking cannot "
                "sign responses. Run 'engage_rotate_tool_key --if-missing'."
            )
        else:
            self._fail(f"LTI signing: {problem}")

    def check_proxy_ssl(self) -> None:
        """Verify reverse proxy SSL header configuration.

        The header only matters behind a TLS-terminating proxy. A DEBUG install on plain http has
        none (the dev stack publishes runserver directly), so an unset header is expected there and
        is not a warning. Every other install with the header unset still warns.
        """
        header = getattr(settings, "SECURE_PROXY_SSL_HEADER", None)
        if header is not None:
            self._ok("SECURE_PROXY_SSL_HEADER is configured.")
            return
        debug: bool = getattr(settings, "DEBUG", False)
        base_url = str(getattr(settings, "ENGAGE_PUBLIC_BASE_URL", "") or "").strip()
        if debug and base_url.lower().startswith("http://"):
            self._ok("SECURE_PROXY_SSL_HEADER is unset; DEBUG on plain http has no TLS proxy.")
            return
        self._warn(
            "SECURE_PROXY_SSL_HEADER is None (ENGAGE_TRUST_PROXY off); "
            "reverse proxy deployments must set ENGAGE_TRUST_PROXY=1."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Execute doctor diagnostic suite and evaluate exit conditions.

        Args:
            *args: Positional command arguments.
            **options: Named options passed via CLI flags.
        """
        strict: bool = bool(options.get("strict", False))
        skip_network: bool = bool(options.get("skip_network", False))

        self.stdout.write("Running Engage operational doctor diagnostics...")
        # The database check runs first. When it fails, the checks that read the database are
        # skipped, so an outage is one reported failure and not a traceback from the first query.
        database_up = self.check_database()
        self.check_secret_key()
        self.check_secrets_key()
        if database_up:
            self.check_migrations()
            self.check_cache_table()
            self.check_login_providers_and_lti(skip_network=skip_network)
            self.check_tool_key()
            self.check_campus_time_zone()
        else:
            self._info(
                "Skipped the checks that read the database (migrations, cache table, login "
                "providers and LTI, LTI tool key, campus time zone) because it is unavailable."
            )
        self.check_rate_limit_cache()
        self.check_staticfiles()
        self.check_public_base_url()
        self.check_insecure_local()
        self.check_debug_exposed()
        self.check_dynamic_registration()
        self.check_proxy_ssl()

        self.stdout.write(
            f"\nDoctor diagnostics complete: "
            f"{self.ok_count} passed, {self.warn_count} warnings, {self.fail_count} failures."
        )

        if self.fail_count > 0:
            raise CommandError(f"Doctor diagnostics found {self.fail_count} failure(s).")
        if strict and self.warn_count > 0:
            sys.exit(1)
