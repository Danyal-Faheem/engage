"""Checks of the login providers, the LTI registrations and the LMS connectors."""

from __future__ import annotations

import re
import ssl
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import urllib3
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Count, OuterRef, Q, Subquery
from django.utils import timezone
from requests.utils import get_environ_proxies, select_proxy

from engage.connectors.adapters import get_adapter
from engage.connectors.http import operator_hint
from engage.connectors.models import Connector, SyncJob
from engage.http_guard import (
    REASON_HOST_REFUSED,
    REASON_UNRESOLVABLE,
    REASON_URL,
    EgressPolicy,
    GuardError,
    egress_policy_for,
    guarded_request,
    parse_target,
)
from engage.identity.adapters import sign_in_is_guarded
from engage.identity.models import LoginProvider, SAMLProviderConfig, is_loopback_host
from engage.identity.saml import build_sp_urls
from engage.lti.models import AgsScoreJob, LTIRegistration
from engage.lti.services import PublicUrlNotConfiguredError
from engage.secret_store import SecretStoreError, decrypt

from .install_checks import tool_key_problem
from .results import MORE_DETAIL, CheckResult, exception_label, fail, info, isolate, ok, warn

# A sync job is treated as repeatedly failing once it has been attempted this many times.
REPEATED_FAILURE_ATTEMPTS = 3
# How many failing courses the job-queue warning names in full.
FAILING_JOBS_SHOWN = 5
# How long a grade that failed for good is worth a warning.
FAILED_GRADE_DAYS = 7
# Seconds a probe may take to connect, and again to answer.
PROBE_TIMEOUT = 3.0

_ERROR_CODE = re.compile(r"[a-z0-9_]{1,64}")
# What the page says about each error code of a connector request.
_CONNECTOR_PROBLEMS = {
    "auth_failed": "the LMS does not accept its credentials.",
    "rate_limited": "the LMS asks Engage to send fewer requests.",
    "forbidden": "the LMS refuses access, or its address may not be used.",
    "not_found": "the LMS does not know the address that Engage asked for.",
    "too_large": "the LMS sends more data than Engage accepts.",
    "invalid_payload": "the LMS sends an answer that Engage cannot read.",
    "upstream_error": "the LMS does not answer correctly.",
}
# Seconds to connect and to wait for an answer when a connector's request is not tried again.
QUICK_TIMEOUT = (3.0, 10.0)
# Why the guard sent no request, by its reason. The advice is the same in the browser.
_REFUSED_PROBES = {
    REASON_HOST_REFUSED: (
        "its address is private, and Engage connects to those only through an internal URL"
    ),
    REASON_UNRESOLVABLE: "its host name does not resolve from the Engage server",
    REASON_URL: "its URL uses plain http:// or is not valid",
}


@dataclass(frozen=True)
class Subject:
    """What a finding is about, as the page and the command line name it.

    Attributes:
        page: Name for the browser.
        command: Name for the command line, which can hold a primary key or a client ID.
    """

    page: str
    command: str


def _request_status(url: str, policy: EgressPolicy) -> int:
    """Ask one URL for an answer and return only its HTTP status.

    Args:
        url: The URL to request.
        policy: Which addresses and schemes the request may use.

    Returns:
        The status, also of a redirect, which is never followed.

    Raises:
        GuardError: If the guard refuses the address or no answer arrives.
    """
    try:
        return guarded_request(
            "GET",
            url,
            max_bytes=0,  # the guard gives up on the body as soon as it knows the status
            headers={"Accept": "*/*", "User-Agent": "Engage-Doctor/1.0"},
            allow_http=policy.allow_http,
            allow_private=policy.allow_private,
            timeout=(PROBE_TIMEOUT, PROBE_TIMEOUT),
            total_deadline=2 * PROBE_TIMEOUT,
            decode_content=True,
        ).status_code
    except GuardError as error:
        if error.status_code is None:
            raise
        return error.status_code


def _no_answer_reason(error: GuardError, policy: EgressPolicy) -> tuple[str, str]:
    """Say why a probe got no answer, without the text of the exception.

    Args:
        error: What the guard raised.
        policy: The policy of the refused or failed request.

    Returns:
        The reason for the page, then for the command line, which gets the class name of a
        connection error (``ConnectionRefusedError``).
    """
    reason = _REFUSED_PROBES.get(error.reason)
    if error.reason == REASON_HOST_REFUSED and policy.allow_private:
        reason = "its address is link-local, and Engage never connects to those"
    if reason is not None:
        return reason, reason
    cause: BaseException = error
    while cause.__cause__ is not None:
        cause = cause.__cause__
    # The page does not say whether a port is closed or silent, so it cannot be used to map a host.
    if isinstance(cause, (ssl.SSLError, urllib3.exceptions.SSLError)):
        page = "the HTTPS connection to it fails, for example because of its certificate"
    else:
        page = "Engage gets no answer"
    return page, type(cause).__name__


def _probe(
    url: str, subject: Subject, policy: EgressPolicy, *, is_jwks: bool = False
) -> CheckResult:
    """Probe an external HTTP(S) endpoint with a short timeout.

    Any HTTP response, including a 3xx, shows the endpoint is reachable. An LMS root often
    redirects to its public name, which may not resolve from the Engage container, so redirects are
    not followed.

    Args:
        url: Target URL to probe. It comes from a row that staff saved, never from a request.
        subject: The endpoint's name.
        policy: Which addresses and schemes the request may use. It must match what the real
            requests to this endpoint may use.
        is_jwks: Whether this probe is for a JWKS endpoint requiring HTTP 200.

    Returns:
        The finding. The page text never holds the URL.
    """
    try:
        code = _request_status(url, policy)
    except GuardError as error:
        page, command = _no_answer_reason(error, policy)
        return warn(
            f"{subject.page} cannot be reached: {page}.",
            command=f"{subject.command} unreachable at {url} ({command}).",
            network=True,
        )
    if 200 <= code < 300 or (not is_jwks and (300 <= code < 400 or code in {401, 403, 405})):
        return ok(
            f"{subject.page} can be reached.",
            command=f"{subject.command} reachable ({url}) [status {code}].",
            network=True,
        )
    return warn(
        f"{subject.page} answers with HTTP {code}.",
        command=f"{subject.command} returned HTTP {code} at {url}.",
        network=True,
    )


def _check_stored_secret(
    subject: Subject, env_name: str, source: str, secret: str, stored: str = ""
) -> Iterator[CheckResult]:
    """Report whether a row's client secret is available, without printing it.

    The page does not repeat the variable's name, because people paste the secret itself there.

    Args:
        subject: Name of the row.
        env_name: Environment variable the row names, possibly blank.
        source: ``secret_source`` of the row.
        secret: The resolved secret; only its presence is used.
        stored: The stored encrypted value, only to know whether one exists.
    """
    page, label = subject.page, subject.command
    if source == "blocked":
        yield fail(
            f"{page}: the environment variable it names is one of Engage's own settings, so it is "
            "not used as this secret. Put the secret in its own variable and name that one.",
            command=(
                f"{label}: '{env_name}' is one of Engage's own settings, so it is not used as "
                "this secret. Put the secret in its own variable and name that one."
            ),
        )
    elif source == "none":
        hint = f" '{env_name}'" if env_name else ""
        yield fail(
            f"{page}: it has no secret. No secret is stored, and the environment variable it "
            "names is missing or empty.",
            command=f"{label}: missing or empty environment secret{hint} and no stored secret.",
        )
    elif not secret.strip():
        problem = (
            "the stored secret cannot be decrypted with ENGAGE_SECRETS_KEY (wrong or missing key)."
        )
        yield fail(f"{page}: {problem}", command=f"{label}: {problem}")
    elif source == "environment":
        yield ok(
            f"{page}: its secret is set in the environment.",
            command=f"{label}: secret found in environment '{env_name}'.",
        )
        if stored:
            problem = (
                "a stored secret also exists but the environment variable wins, "
                "so a Moodle rotation push would be ignored until the variable is removed."
            )
            yield warn(f"{page}: {problem}", command=f"{label}: {problem}")
    else:
        yield ok(
            f"{page}: its secret is stored encrypted.",
            command=f"{label}: secret found in the database (encrypted).",
        )


def _check_oidc_provider(
    provider: LoginProvider, subject: Subject, *, network: bool
) -> Iterator[CheckResult]:
    """Validate an enabled OIDC LoginProvider's URLs, credentials, scopes, and discovery.

    Args:
        provider: Enabled OIDC LoginProvider instance.
        subject: Name of the provider.
        network: Whether to probe the discovery endpoint.
    """
    page, label = subject.page, subject.command
    if not provider.issuer.strip():
        yield fail(
            f"{page}: OIDC issuer URL is empty.", command=f"{label}: OIDC issuer URL is empty."
        )
    if not provider.client_id.strip():
        yield fail(
            f"{page}: OIDC client_id is empty.", command=f"{label}: OIDC client_id is empty."
        )

    urls_valid = True
    for field_label, url in (
        ("issuer", provider.issuer),
        ("discovery_url", provider.discovery_url),
    ):
        if not url:
            continue
        problem = ""
        try:
            target = parse_target(url, allow_http=True)
        except GuardError:
            problem = f"invalid OIDC {field_label} URL."
        else:
            if target.scheme == "http" and not (settings.DEBUG or is_loopback_host(target.host)):
                problem = f"OIDC {field_label} must use https:// outside local development."
        if problem:
            yield fail(f"{page}: {problem}", command=f"{label}: {problem}")
            urls_valid = False

    if provider.client_secret_env or provider.client_secret_encrypted:
        yield from _check_stored_secret(
            subject,
            provider.client_secret_env,
            provider.secret_source,
            provider.client_secret,
            provider.client_secret_encrypted,
        )
    else:
        problem = "no client secret configured (valid only for public PKCE OIDC clients)."
        yield warn(f"{page}: {problem}", command=f"{label}: {problem}")

    if provider.scopes.strip() and "openid" not in provider.scopes.split():
        yield warn(
            f"{page}: its scopes do not include 'openid'.",
            command=f"{label}: scopes '{provider.scopes}' missing 'openid'.",
        )

    if network and urls_valid and provider.issuer.strip():
        probe_url = (
            provider.discovery_url
            or f"{provider.issuer.rstrip('/')}/.well-known/openid-configuration"
        )
        yield _probe(
            probe_url,
            Subject(
                f"The OIDC discovery address of login provider '{provider.name}'",
                f"LoginProvider '{provider.name}' OIDC discovery",
            ),
            egress_policy_for(probe_url),
        )


def _certificate_problem(certificate: x509.Certificate, now: datetime) -> str:
    """Say what is wrong with a certificate's dates, or return an empty string."""
    if certificate.not_valid_after_utc <= now:
        return "has expired"
    if certificate.not_valid_before_utc > now:
        return "is not yet valid"
    return ""


def _saml_problems(config: SAMLProviderConfig) -> Iterator[tuple[str, str]]:
    """Find what is wrong with a SAML provider's URLs, certificates and keys.

    Args:
        config: The provider's SAML settings.

    Yields:
        The level and a sentence. No sentence repeats a value from the settings.
    """
    if not config.idp_entity_id.strip():
        yield "fail", "SAML idp_entity_id is empty."

    if not config.idp_sso_url.strip():
        yield "fail", "SAML idp_sso_url is empty."
    else:
        try:
            target = parse_target(config.idp_sso_url, allow_http=True)
        except GuardError:
            yield "fail", "invalid SAML idp_sso_url."
        else:
            if target.scheme == "http" and not (settings.DEBUG or is_loopback_host(target.host)):
                yield "fail", "SAML idp_sso_url must use https:// outside local development."

    if not (config.want_assertions_signed or config.want_response_signed):
        yield (
            "fail",
            "at least one of want_assertions_signed or want_response_signed must be enabled.",
        )

    now = timezone.now()
    if not config.idp_x509_cert_pem.strip():
        yield "fail", "missing primary IdP X.509 certificate."
    else:
        try:
            cert = x509.load_pem_x509_certificate(config.idp_x509_cert_pem.encode("utf-8"))
        except Exception:
            yield "fail", "invalid primary IdP X.509 certificate PEM."
        else:
            problem = _certificate_problem(cert, now)
            yield (
                "fail" if problem else "ok",
                f"primary IdP X.509 certificate {problem or 'is valid'}.",
            )

    if config.idp_x509_cert_rollover_pem.strip():
        try:
            rollover = x509.load_pem_x509_certificate(
                config.idp_x509_cert_rollover_pem.encode("utf-8")
            )
        except Exception:
            yield "fail", "invalid rollover IdP X.509 certificate PEM."
        else:
            problem = _certificate_problem(rollover, now)
            if problem:
                yield "warn", f"rollover IdP X.509 certificate {problem}."

    if config.sp_private_key_encrypted:
        try:
            decrypt(config.sp_private_key_encrypted)
        except SecretStoreError:
            yield (
                "fail",
                "stored SAML SP private key cannot be decrypted with ENGAGE_SECRETS_KEY.",
            )

    if config.authn_requests_signed:
        yield from _saml_signing_problems(config, now)


def _saml_signing_problems(config: SAMLProviderConfig, now: datetime) -> Iterator[tuple[str, str]]:
    """Find what stops Engage from signing SAML requests.

    Args:
        config: The settings of a provider whose requests are signed.
        now: The time to compare the certificate's dates with.

    Yields:
        The level and a sentence. No sentence repeats a value from the settings.
    """
    sp_cert: x509.Certificate | None = None
    if not config.sp_x509_cert_pem.strip():
        yield "fail", "SAML authn_requests_signed requires sp_x509_cert_pem."
    else:
        try:
            sp_cert = x509.load_pem_x509_certificate(config.sp_x509_cert_pem.encode("utf-8"))
        except Exception:
            yield "fail", "invalid SAML sp_x509_cert_pem."
        else:
            problem = _certificate_problem(sp_cert, now)
            if problem:
                yield "fail", f"SAML SP X.509 certificate {problem}."

    sp_key_pem = config.resolve_sp_private_key().strip()
    if not sp_key_pem:
        yield "fail", "SAML authn_requests_signed requires a resolvable SP key."
        return
    try:
        sp_key = serialization.load_pem_private_key(sp_key_pem.encode("utf-8"), password=None)
    except Exception:
        yield "fail", "SAML SP private key is not a valid PEM key."
        return
    if not isinstance(sp_key, (rsa.RSAPrivateKey, ec.EllipticCurvePrivateKey)):
        yield "fail", "SAML SP private key must use RSA or ECDSA."
    elif sp_cert is not None:
        spki = (serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        if sp_cert.public_key().public_bytes(*spki) != sp_key.public_key().public_bytes(*spki):
            yield "fail", "SAML SP certificate does not match SP private key."


def _check_saml_provider(provider: LoginProvider, subject: Subject) -> Iterator[CheckResult]:
    """Validate an enabled SAML 2.0 LoginProvider's config, certificates, keys, and URLs.

    Args:
        provider: Enabled SAML LoginProvider instance.
        subject: Name of the provider.
    """
    page, label = subject.page, subject.command
    try:
        config = provider.saml_config
    except ObjectDoesNotExist:
        yield fail(
            f"{page}: missing SAMLProviderConfig.", command=f"{label}: missing SAMLProviderConfig."
        )
        return

    report = {"ok": ok, "warn": warn, "fail": fail}
    for level, sentence in _saml_problems(config):
        yield report[level](f"{page}: {sentence}", command=f"{label}: {sentence}")

    try:
        sp_entity_id, acs_url = build_sp_urls(config)
    except PublicUrlNotConfiguredError as exc:
        # The error is one of Engage's own fixed sentences about ENGAGE_PUBLIC_BASE_URL.
        problem = f"SAML SP URLs unavailable ({exc})."
        yield fail(f"{page}: {problem}", command=f"{label}: {problem}")
    else:
        yield ok(
            f"{page}: SAML SP configured.",
            command=f"{label}: SAML SP configured (entityID={sp_entity_id}, acs={acs_url}).",
        )


def _check_login_provider(provider: LoginProvider, *, network: bool) -> Iterator[CheckResult]:
    """Validate one enabled login provider.

    Args:
        provider: The provider.
        network: Whether to probe its address.
    """
    name = f"Login provider '{provider.name}'"
    subject = Subject(name, f"LoginProvider '{provider.name}' ({provider.pk})")
    if provider.kind == "saml":
        yield from _check_saml_provider(provider, subject)
        return

    guarded = True
    try:
        guarded = sign_in_is_guarded(provider)
    except ValueError:
        problem = "has an unsupported login provider kind."
        yield fail(f"{name} {problem}", command=f"LoginProvider '{provider.name}' {problem}")
        if provider.kind == "oidc":
            return
    if provider.kind == "oidc":
        yield from _check_oidc_provider(provider, subject, network=network)
        return

    yield from _check_stored_secret(
        subject,
        provider.client_secret_env,
        provider.secret_source,
        provider.client_secret,
        provider.client_secret_encrypted,
    )
    probe_url = provider.internal_base_url or provider.base_url
    if not (network and probe_url):
        return
    if not guarded and select_proxy(probe_url, get_environ_proxies(probe_url)):
        yield info(
            f"Login provider '{provider.name}': sign-in reaches the LMS through the proxy of this "
            "server, which this check does not use. Sign in once to test it.",
            network=True,
        )
        return
    yield _probe(
        probe_url,
        Subject(
            f"The LMS of login provider '{provider.name}'",
            f"LoginProvider '{provider.name}' endpoint",
        ),
        # Without the guard, sign-in reaches any address. The guard still keeps this probe away
        # from link-local ones, such as cloud metadata.
        egress_policy_for(probe_url, internal_base_url=provider.internal_base_url)
        if guarded
        else EgressPolicy(allow_private=True, allow_http=True),
    )


def sign_in_is_configured() -> bool:
    """Say whether anyone can sign in through a login provider or an LTI tool.

    Returns:
        True when at least one login provider or LTI registration is enabled.
    """
    return (
        LoginProvider.objects.filter(enabled=True).exists()
        or LTIRegistration.objects.filter(enabled=True).exists()
    )


def check_sign_in(network: bool) -> Iterator[CheckResult]:
    """Validate the enabled login providers, and warn when there is no way to sign in.

    Args:
        network: Whether to probe the providers' addresses.
    """
    if not sign_in_is_configured():
        yield warn("No enabled login providers or LTI tools are configured.")
    for provider in LoginProvider.objects.filter(enabled=True):
        yield from isolate(
            f"Login provider '{provider.name}'", _check_login_provider(provider, network=network)
        )


def _lms_host(url: str) -> str:
    """Return the public host name in an LMS address, for the page.

    Args:
        url: The address that the LMS publishes for itself.

    Returns:
        The host name without a port or credentials, or "an LMS" for an IP address or a name that
        only the internal network knows.
    """
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        host = ""
    # The last label of an IPv4 address is a number, and an IPv6 address has no dot.
    return host if "." in host and not host.rpartition(".")[2].isdigit() else "an LMS"


def check_lti_registrations(network: bool) -> Iterator[CheckResult]:
    """Probe the key set address of each enabled LTI registration.

    Args:
        network: Whether network checks run. Without them there is nothing to check.
    """
    if not network:
        return
    for registration in LTIRegistration.objects.filter(enabled=True):
        jwks_url = registration.trusted_internal_jwks_url or registration.platform_jwks_url
        if not jwks_url:
            continue
        # A launch reads the key set from any address that staff typed. Only an address that came
        # from the platform, through Dynamic Registration, must be public.
        typed_by_staff = bool(registration.trusted_internal_jwks_url) or (
            registration.source == LTIRegistration.Source.MANUAL
        )
        yield _probe(
            jwks_url,
            Subject(
                f"The LTI key set of {_lms_host(registration.issuer)}",
                f"LTIRegistration '{registration}' JWKS endpoint",
            ),
            EgressPolicy(allow_private=True, allow_http=True)
            if typed_by_staff
            else egress_policy_for(jwks_url),
            is_jwks=True,
        )


def _check_nrps_connector(connector: Connector) -> CheckResult:
    """Validate the registration and the signing key of a connector that reads rosters over LTI.

    Args:
        connector: An LTI NRPS connector.

    Returns:
        The finding.
    """
    name = f"Connector '{connector.name}'"
    label = f"{name} ({connector.pk})"
    registration = connector.registration
    if registration is None:
        problem = "missing LTI registration."
        return fail(f"{name}: {problem}", command=f"{label}: {problem}")
    if not registration.enabled:
        return warn(
            f"{name}: the LTI registration of {_lms_host(registration.issuer)} is disabled.",
            command=f"{label}: LTI registration '{registration}' is disabled.",
        )
    if not (isinstance(registration.auth_token_url, str) and registration.auth_token_url.strip()):
        problem = "LTI registration has no auth_token_url."
        return fail(f"{name}: {problem}", command=f"{label}: {problem}")
    page, command = tool_key_problem()
    if page:
        return fail(f"{name}: {page}", command=f"{label}: {command}")
    return ok(f"{name}: LTI Advantage signing key and token URL configured.")


def _check_connector_route(connector: Connector) -> Iterator[CheckResult]:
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
        yield warn(
            f"Connector '{connector.name}': the base URL is plain http://, so the client "
            "secret and the rosters travel unencrypted. Use an https:// base URL."
        )
    # The value can hold a password, so only the variable names are printed.
    if select_proxy(url, get_environ_proxies(url)):
        yield warn(
            f"Connector '{connector.name}': HTTP_PROXY, HTTPS_PROXY or ALL_PROXY covers the "
            "LMS address, but connectors ignore proxies and connect directly. Make sure "
            "Engage can reach the LMS without the proxy, then add its host to NO_PROXY."
        )


def _probe_connector(connector: Connector, *, retry: bool) -> Iterator[CheckResult]:
    """Ask the LMS whether it accepts the credentials that the connector has now.

    Args:
        connector: The connector whose own check runs.
        retry: Whether a request that fails is tried again, as in a roster sync. Without it, the
            wait for an answer is shorter too.
    """
    name = f"Connector '{connector.name}'"
    try:
        adapter = get_adapter(connector)
        # An LTI NRPS connector has no client, because its check sends nothing.
        client = getattr(adapter, "client", None)
        if client is not None:
            client.own_tokens = {}
            client.max_pages = 1
            if not retry:
                client.max_attempts = 1
                client.timeout = QUICK_TIMEOUT
        findings = adapter.check()
    except Exception as exc:
        yield warn(
            f"{name}: the test request to the LMS failed. {MORE_DETAIL}",
            command=f"{name} upstream probe failed: {exception_label(exc)}",
            network=True,
        )
        return
    # A finding can repeat a word that the LMS sent, so the page only uses it to pick a sentence.
    for finding in findings:
        problem = operator_hint(finding) or next(
            (text for code, text in _CONNECTOR_PROBLEMS.items() if code in finding),
            "the test of this connector found a problem.",
        )
        yield warn(
            f"{name}: {problem} {MORE_DETAIL}",
            command=f"{name} check finding: {finding}",
            network=True,
        )
    if not findings:
        yield ok(
            f"{name}: the LMS accepts its requests."
            if client is not None
            else f"{name}: its settings are complete. Only a roster sync tests the connection.",
            command=f"{name} upstream probe passed.",
            network=True,
        )


def _check_connector_queue(connector: Connector) -> Iterator[CheckResult]:
    """Report sync jobs that wait too long, keep failing or never finish.

    Args:
        connector: The connector whose jobs to check.
    """
    name = f"Connector '{connector.name}'"
    now = timezone.now()
    threshold: timedelta = 2 * connector.sync_interval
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
            yield warn(
                f"{name}: a roster sync has waited longer than two sync intervals. The background "
                "worker may not be running.",
                command=(
                    f"{name}: oldest due SyncJob ({oldest_due.id}) "
                    f"has waited longer than 2 * sync_interval ({age} > {threshold}); "
                    "sync worker not running."
                ),
            )
    failing = _repeatedly_failing_jobs(connector)
    if failing:
        queue_healthy = False
        yield _failing_jobs_result(connector, failing)
    if queue_healthy:
        yield ok(f"{name}: job queue healthy.")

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
        yield warn(
            f"{name}: a roster sync has run for longer than two sync intervals. The background "
            "worker may have crashed.",
            command=(
                f"{name}: stale RUNNING SyncJob ({stale_running.id}) "
                f"claimed longer than 2 * sync_interval ({age} > {threshold}); "
                "sync worker may have crashed."
            ),
        )


def _check_connector(connector: Connector, *, network: bool, retry: bool) -> Iterator[CheckResult]:
    """Validate one enabled connector and its queue.

    Args:
        connector: The connector.
        network: Whether to send test requests to its LMS.
        retry: Whether a test request that fails is tried again.
    """
    name = f"Connector '{connector.name}'"
    if connector.kind == Connector.Kind.LTI_NRPS:
        yield _check_nrps_connector(connector)
    else:
        yield from _check_stored_secret(
            Subject(name, f"{name} ({connector.pk})"),
            connector.client_secret_env,
            connector.secret_source,
            connector.client_secret,
            connector.client_secret_encrypted,
        )
        yield from _check_connector_route(connector)

    provider = connector.login_provider
    if provider is not None and connector.client_id and connector.client_id == provider.client_id:
        problem = "use separate client credentials for connector and login."
        yield warn(
            f"{name} uses the same client_id as login provider '{provider.name}'; {problem}",
            command=(
                f"{name} uses the same client_id as its LoginProvider '{provider.name}'; {problem}"
            ),
        )

    if network:
        yield from _probe_connector(connector, retry=retry)
    yield from _check_connector_queue(connector)


def check_connectors(network: bool, *, retry: bool) -> Iterator[CheckResult]:
    """Validate the enabled connectors: secret, route, credentials and job queue.

    Args:
        network: Whether to send test requests to each LMS.
        retry: Whether a test request that fails is tried again, which can take minutes.
    """
    for connector in Connector.objects.filter(enabled=True).select_related(
        "login_provider", "registration"
    ):
        yield from isolate(
            f"Connector '{connector.name}'",
            _check_connector(connector, network=network, retry=retry),
        )


def _repeatedly_failing_jobs(connector: Connector) -> list[SyncJob]:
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


def error_code_for_page(code: str) -> str:
    """Return a stored error code when it is one of Engage's own words, for the page.

    Args:
        code: The code stored on a job.

    Returns:
        The code, or "unknown" for an empty value or for text that is not a code.
    """
    return code if _ERROR_CODE.fullmatch(code) else "unknown"


def _failing_jobs_result(connector: Connector, jobs: list[SyncJob]) -> CheckResult:
    """Describe the courses whose sync keeps failing.

    Args:
        connector: Connector the jobs belong to.
        jobs: Repeatedly failing jobs from _repeatedly_failing_jobs.

    Returns:
        One warning naming up to FAILING_JOBS_SHOWN courses. The page shows each error code, and
        the command line also shows the status, the attempts and the stored detail.
    """
    described = []
    for_page = []
    for job in jobs[:FAILING_JOBS_SHOWN]:
        course_key = job.course.external_id if job.course else "unknown course"
        detail = f": {job.error_detail}" if job.error_detail else ""
        described.append(
            f"{course_key} ({job.status}, {job.attempts} attempts, "
            f"error {job.error_code or 'none'}{detail})"
        )
        for_page.append(f"{course_key} ({error_code_for_page(job.error_code)})")
    more = len(jobs) - FAILING_JOBS_SHOWN
    suffix = f"; and {more} more" if more > 0 else ""
    name = f"Connector '{connector.name}'"
    return warn(
        f"{name}: the roster sync keeps failing for {len(jobs)} course(s), with these error "
        "codes: " + "; ".join(for_page) + suffix + ".",
        command=(
            f"{name}: {len(jobs)} course(s) failing repeatedly "
            "(latest sync job failed, or is backing off after "
            f"{REPEATED_FAILURE_ATTEMPTS}+ attempts): " + "; ".join(described) + suffix + "."
        ),
    )


def check_failed_grades() -> Iterator[CheckResult]:
    """Warn about grades that Engage gave up sending to an LMS. No student is named."""
    failed = AgsScoreJob.objects.filter(
        status=AgsScoreJob.Status.FAILED,
        finished_at__gte=timezone.now() - timedelta(days=FAILED_GRADE_DAYS),
    )
    counts: Counter[str] = Counter()
    # order_by() drops the model's own order, which would split the groups.
    for code, count in failed.order_by().values_list("error_code").annotate(Count("pk")):
        counts[error_code_for_page(code)] += count
    if not counts:
        yield ok(f"No grade for an LMS failed in the last {FAILED_GRADE_DAYS} days.")
        return
    codes = ", ".join(f"{code} ({count})" for code, count in sorted(counts.items()))
    yield warn(
        f"{counts.total()} grade(s) for an LMS failed in the last {FAILED_GRADE_DAYS} days, with "
        f"these error codes: {codes}. Engage does not send them again by itself. The admin lists "
        "them under LTI > Ags score jobs, with the reason. To send them again, see 'Repair a "
        "course where it is blank' in docs/install/open-edx-tutor.md."
    )
