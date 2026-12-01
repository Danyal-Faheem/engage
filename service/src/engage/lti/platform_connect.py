"""Accept connector credentials pushed by a dynamically registered platform (Moodle).

The platform proves who it is with a short-lived RS256 JWT signed by the private key behind the
JWKS it published at registration. The JWT names the registration (``iss`` is the platform issuer,
``aud`` is Engage's ``client_id`` there), carries a unique ``jti`` and the SHA-256 of the request
body (``bsh``). Nothing in the body decides who the caller is.

Secrets are never logged or returned. See ``IMPLEMENTATION_PLAN.md`` step 7.10.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import requests
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from engage.audit.models import AuditEvent
from engage.audit.services import record
from engage.connectors.models import Connector
from engage.connectors.services import request_nudge_sync, request_sync, save_connector
from engage.http_guard import (
    STREAM_CHUNK_SIZE,
    GuardError,
    ResponseTooLarge,
    check_declared_length,
    guarded_request,
    normalize_site_url,
    origin_of,
    read_capped_body,
)
from engage.identity.models import LoginProvider
from engage.secret_store import SecretStoreError, encrypt, key_problem

from .models import ConnectAssertion, LTIRegistration
from .provider_sites import provider_matches_issuer_site

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 16 * 1024
MAX_ASSERTION_LIFETIME = timedelta(minutes=5)
CLOCK_LEEWAY_SECONDS = 30
RATE_LIMIT_ATTEMPTS = 10
RATE_LIMIT_ADDRESS_ATTEMPTS = 30
RATE_LIMIT_WINDOW_SECONDS = 60
# Nudges are best-effort and the plugin already coalesces them, so they get their own budget.
NUDGE_ATTEMPTS = 30
NUDGE_ADDRESS_ATTEMPTS = 60
JWKS_MAX_BYTES = 256 * 1024
JWKS_TIMEOUT = (3.0, 5.0)
JWKS_CACHE_TIMEOUT = 300
JWKS_NEGATIVE_CACHE_TIMEOUT = 60
MIN_JTI_LENGTH = 16
MAX_SECRET_LENGTH = 512
APPLIED_ACTION = "platform_connect.applied"
DISCONNECT_ACTION = "platform_connect.disconnected"
NUDGE_CHANNEL = "nudge"
NUDGE_REASONS = frozenset({"enrolment", "group", "cohort"})

_ERRORS: dict[str, tuple[int, str]] = {
    "invalid_json": (400, "The body is not a JSON object."),
    "invalid_payload": (400, "The credentials in the body are missing or malformed."),
    "base_url_mismatch": (400, "base_url must match the registered platform's issuer URL."),
    "missing_assertion": (401, "Send the signed assertion as 'Authorization: Bearer <jwt>'."),
    "invalid_assertion": (
        401,
        "The assertion is malformed, or its claims or registration are wrong.",
    ),
    "bad_signature": (401, "The assertion signature does not match the platform's keys."),
    "expired": (401, "The assertion is expired or its lifetime is longer than five minutes."),
    "replayed": (401, "This assertion was already used."),
    "pending_approval": (409, "The registration is not approved (or was disabled) in Engage."),
    "not_dynamic": (409, "Only a dynamically registered platform can push credentials."),
    "connector_conflict": (409, "A different registration already owns this connector."),
    "too_large": (413, "The request body is too large."),
    "rate_limited": (429, "Too many attempts for this registration. Try again in a minute."),
    "jwks_unavailable": (502, "Engage could not fetch the platform's keys."),
    "secrets_key_missing": (503, "ENGAGE_SECRETS_KEY is not set on the Engage server."),
    "secrets_key_invalid": (503, "ENGAGE_SECRETS_KEY on the Engage server is not a valid key."),
}


class ConnectError(Exception):
    """A push was refused. ``code`` is stable and the detail is fixed text, never a secret."""

    def __init__(self, code: str) -> None:
        """Create the error.

        Args:
            code: A key of ``_ERRORS``.
        """
        super().__init__(code)
        self.code = code

    @property
    def status_code(self) -> int:
        """Return the HTTP status for this code."""
        return _ERRORS[self.code][0]

    @property
    def detail(self) -> str:
        """Return the fixed human text for this code."""
        return _ERRORS[self.code][1]


@dataclass(frozen=True)
class ConnectResult:
    """What a successful push did."""

    connector_id: str
    login_provider_id: str | None
    created: bool


@dataclass(frozen=True)
class _Credentials:
    """The validated body of a push. Never printed: it holds secrets."""

    base_url: str
    site_name: str
    ws_token: str
    oauth_client_id: str
    oauth_client_secret: str

    def __repr__(self) -> str:
        """Hide the secrets."""
        return "<_Credentials>"


def _digest(value: str) -> str:
    """Return the SHA-256 hex digest of a string.

    Args:
        value: Text to hash.

    Returns:
        Lowercase hex digest.
    """
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _rate_limit(bucket: str, limit: int) -> None:
    """Count one attempt in a fixed-window bucket and refuse past the limit.

    Args:
        bucket: Cache key suffix, for example a hashed client address or a registration id.
        limit: Attempts allowed per window.

    Raises:
        ConnectError: ``rate_limited`` past ``limit`` per window.
    """
    window = int(time.time() // RATE_LIMIT_WINDOW_SECONDS)
    key = f"lti-connect-attempts:{bucket}:{window}"
    existing = cache.get(key)
    if isinstance(existing, int) and existing >= limit:
        raise ConnectError("rate_limited")
    cache.add(key, 0, RATE_LIMIT_WINDOW_SECONDS)
    try:
        attempts = cache.incr(key)
    except ValueError:
        cache.set(key, 1, RATE_LIMIT_WINDOW_SECONDS)
        attempts = 1
    if attempts > limit:
        raise ConnectError("rate_limited")


def _peek_claims(token: str) -> tuple[str, str]:
    """Read ``iss`` and ``aud`` from an unverified assertion, only to find the registration.

    Args:
        token: The compact JWT.

    Returns:
        The issuer and the audience.

    Raises:
        ConnectError: ``invalid_assertion`` if the token is malformed or not RS256.
    """
    try:
        header = jwt.get_unverified_header(token)
        claims = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        raise ConnectError("invalid_assertion") from None
    issuer, audience = claims.get("iss"), claims.get("aud")
    if header.get("alg") != "RS256" or not isinstance(issuer, str) or not isinstance(audience, str):
        raise ConnectError("invalid_assertion")
    return issuer, audience


def _fetch_jwks(registration: LTIRegistration) -> list[Any]:
    """Fetch the platform's JWKS key list, bypassing the SSRF guard for staff-trusted URLs.

    Args:
        registration: The registration whose JWKS endpoint is queried.

    Returns:
        The ``keys`` list from the JWKS JSON document.

    Raises:
        ConnectError: ``jwks_unavailable`` if the endpoint fails, redirects, is oversized, or
            returns invalid JSON.
    """
    if registration.trusted_internal_jwks_url:
        try:
            with requests.get(
                registration.trusted_internal_jwks_url,
                headers={"Accept": "application/json"},
                timeout=JWKS_TIMEOUT,
                allow_redirects=False,
                stream=True,
            ) as response:
                if 300 <= response.status_code < 400 or response.status_code >= 400:
                    raise ConnectError("jwks_unavailable")
                check_declared_length(response.headers.get("Content-Length"), JWKS_MAX_BYTES)
                raw = read_capped_body(response.iter_content(STREAM_CHUNK_SIZE), JWKS_MAX_BYTES)
            document = json.loads(raw)
            if not isinstance(document, dict):
                raise ValueError
            keys = document.get("keys", [])
            if not isinstance(keys, list):
                raise ValueError
            return keys
        except (
            requests.RequestException,
            ResponseTooLarge,
            ValueError,
            AttributeError,
            RecursionError,
            TypeError,
        ):
            raise ConnectError("jwks_unavailable") from None

    allow_private = bool(settings.DEBUG) and bool(
        getattr(settings, "ENGAGE_DR_ALLOW_PRIVATE_HOSTS", False)
    )
    try:
        guarded = guarded_request(
            "GET",
            registration.platform_jwks_url,
            max_bytes=JWKS_MAX_BYTES,
            allow_http=bool(settings.DEBUG),
            allow_private=allow_private,
            timeout=JWKS_TIMEOUT,
        )
        if guarded.status_code >= 400:
            raise ConnectError("jwks_unavailable")
        document = json.loads(guarded.body)
        if not isinstance(document, dict):
            raise ValueError
        keys = document.get("keys", [])
        if not isinstance(keys, list):
            raise ValueError
        return keys
    except (GuardError, ResponseTooLarge, ValueError, AttributeError, RecursionError, TypeError):
        raise ConnectError("jwks_unavailable") from None


def _matching_rsa_key(keys: list[Any], kid: str | None) -> Any | None:  # noqa: ANN401
    """Pick the matching RSA signature key from a JWKS key list, or ``None`` if absent.

    Args:
        keys: List of JWK dictionaries from a platform JWKS response.
        kid: Key id from the assertion header, if any.

    Returns:
        An RSA public key object, or ``None`` if no unique valid key matches.
    """
    candidates = [
        key
        for key in keys
        if isinstance(key, dict)
        and key.get("kty") == "RSA"
        and key.get("use", "sig") == "sig"
        and (kid is None or key.get("kid") == kid)
    ]
    if kid is None and len(candidates) != 1:
        return None
    if not candidates:
        return None
    try:
        return jwt.PyJWK(candidates[0]).key
    except jwt.PyJWTError:
        return None


def _platform_key(registration: LTIRegistration, kid: str | None) -> Any:  # noqa: ANN401
    """Return the platform RSA signing key, using a short cache with single refetch on miss.

    Args:
        registration: The registration whose JWKS endpoint is read.
        kid: Key id from the assertion header, if any.

    Returns:
        An RSA public key object.

    Raises:
        ConnectError: ``jwks_unavailable`` if the keys cannot be fetched, ``bad_signature`` if no
            key matches.
    """
    cache_key = f"lti-connect-jwks:{_digest(registration.jwks_url.lower())}"
    cached_keys = cache.get(cache_key)
    if isinstance(cached_keys, list):
        key = _matching_rsa_key(cached_keys, kid)
        if key is not None:
            return key
    miss_key = (
        f"lti-connect-jwks:miss:{_digest(registration.jwks_url.lower())}:{_digest(kid or '')}"
    )
    cached_miss = cache.get(miss_key)
    if cached_miss:
        code = (
            cached_miss
            if isinstance(cached_miss, str) and cached_miss in _ERRORS
            else "bad_signature"
        )
        raise ConnectError(code)
    try:
        keys = _fetch_jwks(registration)
    except ConnectError as exc:
        cache.set(miss_key, exc.code, JWKS_NEGATIVE_CACHE_TIMEOUT)
        raise
    if keys:
        cache.set(cache_key, keys, JWKS_CACHE_TIMEOUT)
    key = _matching_rsa_key(keys, kid)
    if key is None:
        cache.set(miss_key, "bad_signature", JWKS_NEGATIVE_CACHE_TIMEOUT)
        raise ConnectError("bad_signature")
    return key


def _verify_assertion(
    token: str, registration: LTIRegistration, body: bytes
) -> tuple[str, datetime]:
    """Verify signature, claims and body binding of an assertion.

    Args:
        token: The compact JWT.
        registration: The registration it names.
        body: The raw request body.

    Returns:
        The ``jti`` and the moment the assertion stops being acceptable.

    Raises:
        ConnectError: For a bad signature, wrong claims, an expired or over-long assertion, or a
            body that does not match ``bsh``.
    """
    try:
        kid = jwt.get_unverified_header(token).get("kid")
    except jwt.PyJWTError:
        raise ConnectError("invalid_assertion") from None
    key = _platform_key(registration, kid if isinstance(kid, str) else None)
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=registration.client_id,
            issuer=registration.issuer,
            leeway=CLOCK_LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "iss", "aud", "jti"]},
        )
    except jwt.ExpiredSignatureError:
        raise ConnectError("expired") from None
    except jwt.InvalidSignatureError:
        raise ConnectError("bad_signature") from None
    except jwt.PyJWTError:
        raise ConnectError("invalid_assertion") from None
    issued, expires = claims["iat"], claims["exp"]
    if not isinstance(issued, int | float) or not isinstance(expires, int | float):
        raise ConnectError("invalid_assertion")
    now = timezone.now()
    issued_at = datetime.fromtimestamp(issued, tz=UTC)
    if expires - issued > MAX_ASSERTION_LIFETIME.total_seconds() or issued_at - now > timedelta(
        seconds=CLOCK_LEEWAY_SECONDS
    ):
        raise ConnectError("expired")
    jti = claims["jti"]
    if not isinstance(jti, str) or len(jti) < MIN_JTI_LENGTH or len(jti) > 255:
        raise ConnectError("invalid_assertion")
    bsh = claims.get("bsh")
    if not isinstance(bsh, str) or not hmac.compare_digest(
        bsh.lower(), hashlib.sha256(body).hexdigest()
    ):
        raise ConnectError("invalid_assertion")
    return jti, datetime.fromtimestamp(expires, tz=UTC) + timedelta(
        seconds=CLOCK_LEEWAY_SECONDS + 60
    )


def _text(value: object, *, max_length: int) -> str | None:
    """Return a stripped non-empty string within a length, else ``None``.

    Args:
        value: Candidate.
        max_length: Maximum length.

    Returns:
        The stripped string or ``None``.
    """
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if 0 < len(value) <= max_length else None


def _issuer_base_url(base_url: str, registration: LTIRegistration) -> str:
    """Normalise a pushed base URL and require it to name the registration's issuer site.

    Args:
        base_url: The ``base_url`` value from the request body.
        registration: The authenticated registration.

    Returns:
        The normalised base URL.

    Raises:
        ConnectError: ``invalid_payload`` if either URL is malformed, ``base_url_mismatch`` if
            they name different sites.
    """
    try:
        norm_base = normalize_site_url(base_url)
        norm_issuer = normalize_site_url(registration.issuer)
    except ValueError:
        raise ConnectError("invalid_payload") from None
    if norm_base != norm_issuer:
        raise ConnectError("base_url_mismatch")
    return norm_base


@sensitive_variables("body", "data", "ws_token", "oauth", "csecret", "client_secret")
def _parse_credentials(body: bytes, registration: LTIRegistration) -> _Credentials:
    """Validate the body of a push.

    Args:
        body: The raw request body.
        registration: The authenticated registration; ``base_url`` must match its issuer URL.

    Returns:
        The validated credentials.

    Raises:
        ConnectError: ``invalid_json``, ``invalid_payload`` or ``base_url_mismatch``.
    """
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise ConnectError("invalid_json") from None
    if not isinstance(data, dict):
        raise ConnectError("invalid_json")
    # A disconnect notice is signed with "action": "disconnect". A connect push never carries it,
    # so a signed notice cannot be used as a push, and the reverse is refused by handle_disconnect.
    if "action" in data:
        raise ConnectError("invalid_payload")
    base_url = _text(data.get("base_url"), max_length=500)
    ws_token = _text(data.get("ws_token"), max_length=MAX_SECRET_LENGTH)
    if base_url is None or ws_token is None:
        raise ConnectError("invalid_payload")
    norm_base = _issuer_base_url(base_url, registration)
    site_name = _text(data.get("site_name"), max_length=100) or ""
    oauth = data.get("oauth")
    client_id = client_secret = ""
    if oauth is not None:
        if not isinstance(oauth, dict):
            raise ConnectError("invalid_payload")
        cid = _text(oauth.get("client_id"), max_length=255)
        csecret = _text(oauth.get("client_secret"), max_length=MAX_SECRET_LENGTH)
        if cid is None or csecret is None:
            raise ConnectError("invalid_payload")
        client_id, client_secret = cid, csecret
    return _Credentials(norm_base, site_name, ws_token, client_id, client_secret)


def _provider_has_conflicting_registration(
    provider: LoginProvider, registration: LTIRegistration
) -> bool:
    """Return whether another registration already owns or conflicts with this provider.

    Args:
        provider: Candidate login provider.
        registration: Registration being connected.

    Returns:
        True if any other registration linked to ``provider`` is enabled or belongs to a
        different normalized site URL; False otherwise.
    """
    try:
        reg_site = normalize_site_url(registration.issuer)
    except ValueError:
        return True
    for other in provider.lti_registrations.exclude(pk=registration.pk):
        if other.enabled:
            return True
        try:
            if normalize_site_url(other.issuer) != reg_site:
                return True
        except ValueError:
            return True
    return False


def _apply_provider(
    registration: LTIRegistration,
    credentials: _Credentials,
    name: str,
) -> LoginProvider:
    """Create or update the Moodle login provider for a registration.

    Args:
        registration: The locked registration.
        credentials: Validated credentials with an OAuth client.
        name: Display name.

    Returns:
        The saved provider.

    Raises:
        ConnectError: ``connector_conflict`` if the registration is paired with another kind or
            site of provider, or another conflicting registration owns the provider.
    """
    provider = registration.login_provider
    if provider is not None:
        if provider.kind != "moodle":
            raise ConnectError("connector_conflict")
        try:
            same_site = normalize_site_url(provider.base_url) == credentials.base_url
        except ValueError:
            same_site = False
        if not same_site or _provider_has_conflicting_registration(provider, registration):
            raise ConnectError("connector_conflict")
    else:
        provider = LoginProvider.objects.filter(
            kind="moodle", base_url=credentials.base_url, client_id=credentials.oauth_client_id
        ).first()
        if provider is None:
            for candidate in LoginProvider.objects.filter(
                kind="moodle", client_id=credentials.oauth_client_id
            ).order_by("pk"):
                try:
                    if normalize_site_url(candidate.base_url) == credentials.base_url:
                        provider = candidate
                        break
                except ValueError:
                    continue
        if provider is not None and _provider_has_conflicting_registration(provider, registration):
            raise ConnectError("connector_conflict")
    if provider is None:
        provider = LoginProvider(kind="moodle", base_url=credentials.base_url)
    else:
        provider.base_url = credentials.base_url
    provider.name = provider.name or name
    provider.client_id = credentials.oauth_client_id
    if provider._state.adding or provider.disabled_by_platform_at is not None:
        provider.enabled = True
        provider.disabled_by_platform_at = None
    elif provider.client_secret_env and os.environ.get(provider.client_secret_env):
        logger.warning(
            "Login provider %s: its environment secret shadows the pushed one", provider.pk
        )
    provider.client_secret_encrypted = encrypt(credentials.oauth_client_secret)
    try:
        provider.full_clean()
        provider.save()
    except (ValidationError, IntegrityError):
        raise ConnectError("invalid_payload") from None
    if registration.login_provider_id != provider.pk:
        registration.login_provider = provider
        registration.save(update_fields=["login_provider", "updated_at"])
    return provider


def _apply_connector(
    registration: LTIRegistration,
    credentials: _Credentials,
    provider: LoginProvider | None,
    name: str,
    *,
    clear_login_provider: bool = False,
) -> tuple[Connector, bool]:
    """Create or update the Moodle connector for a registration.

    Args:
        registration: The locked registration.
        credentials: Validated credentials.
        provider: The paired login provider, if any.
        name: Display name.
        clear_login_provider: Clear any existing ``connector.login_provider`` when the paired
            registration uses a provider this connector does not link: an institutional one, or
            a Moodle core one configured for another site.

    Returns:
        The saved connector and whether it was created.

    Raises:
        ConnectError: ``connector_conflict`` if another registration owns the connector,
            ``invalid_payload`` if it fails validation.
    """
    connector = (
        Connector.objects.filter(kind=Connector.Kind.MOODLE, registration=registration)
        .order_by("created_at")
        .first()
    )
    if connector is None:
        connector = Connector.objects.filter(
            kind=Connector.Kind.MOODLE, base_url=credentials.base_url
        ).first()
        if connector is None:
            for candidate in Connector.objects.filter(kind=Connector.Kind.MOODLE).order_by("pk"):
                try:
                    if normalize_site_url(candidate.base_url) == credentials.base_url:
                        connector = candidate
                        break
                except ValueError:
                    continue
        if connector is not None and connector.registration_id not in (None, registration.pk):
            raise ConnectError("connector_conflict")
    created = connector is None
    if connector is None:
        connector = Connector(kind=Connector.Kind.MOODLE, name=name)
    connector.base_url = credentials.base_url
    connector.registration = registration
    if provider is not None:
        connector.login_provider = provider
    elif clear_login_provider:
        connector.login_provider = None
    if created or connector.disabled_by_platform_at is not None:
        connector.enabled = True
        connector.disabled_by_platform_at = None
    elif connector.client_secret_env and os.environ.get(connector.client_secret_env):
        logger.warning("Connector %s: its environment secret shadows the pushed one", connector.pk)
    connector.client_secret_encrypted = encrypt(credentials.ws_token)
    try:
        save_connector(connector)
    except (ValidationError, IntegrityError):
        raise ConnectError("invalid_payload") from None
    return connector, created


def _queue_sync(connector: Connector) -> None:
    """Queue the first sync after commit; a failure here must not undo an accepted push.

    Args:
        connector: The connector just saved.
    """
    try:
        request_sync(connector)
    except Exception:
        logger.exception("Could not queue the first sync for connector %s", connector.pk)


@sensitive_variables("authorization", "body", "token")
def _authenticate(
    authorization: str, body: bytes, client_address: str, *, channel: str = ""
) -> LTIRegistration:
    """Verify a platform's bearer assertion over the exact body and refuse a replayed ``jti``.

    Shared by the connect, disconnect and nudge pushes, so all are held to the same checks. Each
    channel other than the default has its own rate-limit buckets, so a burst on one endpoint
    cannot use up the attempts that another one needs.

    Args:
        authorization: The ``Authorization`` header value.
        body: The raw request body, at most MAX_BODY_BYTES.
        client_address: The caller's address, for the pre-authentication rate limit.
        channel: The endpoint's rate-limit namespace; empty for connect and disconnect.

    Returns:
        The registration that the assertion names.

    Raises:
        ConnectError: For every refusal, with a stable code.
    """
    if len(body) > MAX_BODY_BYTES:
        raise ConnectError("too_large")
    prefix, address_limit, registration_limit = (
        (f"{channel}:", NUDGE_ADDRESS_ATTEMPTS, NUDGE_ATTEMPTS)
        if channel
        else ("", RATE_LIMIT_ADDRESS_ATTEMPTS, RATE_LIMIT_ATTEMPTS)
    )
    # Pre-authentication limit per caller address: it bounds junk assertions and the JWKS fetches
    # they would trigger, without letting a stranger lock the real platform out.
    _rate_limit(f"{prefix}addr:{_digest(client_address or 'unknown')}", address_limit)
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise ConnectError("missing_assertion")
    issuer, audience = _peek_claims(token)
    registration = LTIRegistration.objects.filter(issuer=issuer, client_id=audience).first()
    if registration is None:
        raise ConnectError("invalid_assertion")
    jti, expires_at = _verify_assertion(token, registration, body)
    _rate_limit(f"{prefix}reg:{registration.pk}", registration_limit)
    try:
        with transaction.atomic():
            ConnectAssertion.objects.create(
                registration=registration,
                jti_hash=_digest(jti),
                expires_at=expires_at,
            )
    except IntegrityError:
        raise ConnectError("replayed") from None
    return registration


@sensitive_variables("authorization", "body", "token", "credentials")
def handle_push(authorization: str, body: bytes, client_address: str = "") -> ConnectResult:
    """Authenticate a pushed credential set and store it.

    Args:
        authorization: The ``Authorization`` header value.
        body: The raw request body, at most MAX_BODY_BYTES.
        client_address: The caller's address, for the pre-authentication rate limit.

    Returns:
        What was created or updated.

    Raises:
        ConnectError: For every refusal, with a stable code.
    """
    registration = _authenticate(authorization, body, client_address)
    with transaction.atomic():
        locked = (
            LTIRegistration.objects.select_for_update(of=("self",))
            .select_related("login_provider")
            .get(pk=registration.pk)
        )
        if locked.source != LTIRegistration.Source.DYNAMIC:
            raise ConnectError("not_dynamic")
        if not locked.enabled:
            raise ConnectError("pending_approval")
        problem = key_problem()
        if problem is not None:
            raise ConnectError(problem.code)
        credentials = _parse_credentials(body, locked)
        host = origin_of(credentials.base_url)[1]
        name = credentials.site_name or f"Moodle ({host})"
        clear_connector_provider = False
        try:
            if (
                locked.login_provider is not None
                and locked.login_provider.kind not in LoginProvider.LMS_KINDS
            ):
                provider = None
                clear_connector_provider = True
            elif locked.login_provider is not None and locked.login_provider.kind == "moodle_core":
                # Moodle 5.3+ core sign-in is configured on the site, so a pushed oauth block is
                # not applied. The connector links the paired provider only on the registration's
                # own site, so a sign-in cannot reach the roster of another site.
                provider = (
                    locked.login_provider
                    if provider_matches_issuer_site(locked.login_provider, locked.issuer)
                    else None
                )
                clear_connector_provider = provider is None
            elif credentials.oauth_client_id:
                provider = _apply_provider(locked, credentials, name)
            else:
                provider = None
            connector, created = _apply_connector(
                locked,
                credentials,
                provider,
                name,
                clear_login_provider=clear_connector_provider,
            )
        except SecretStoreError as err:
            raise ConnectError(err.code if err.code in _ERRORS else "secrets_key_invalid") from None
        record(
            APPLIED_ACTION,
            connector,
            actor_kind=AuditEvent.ActorKind.PLATFORM_PUSH,
            ip_address=client_address or None,
            changes={
                "registration_id": locked.pk,
                "connector_id": connector.pk,
                "login_provider_id": provider.pk if provider is not None else None,
                "created": created,
            },
        )
        transaction.on_commit(lambda: _queue_sync(connector))
    logger.info("Accepted a connect push for registration %s", registration.pk)
    return ConnectResult(
        connector_id=str(connector.pk),
        login_provider_id=str(provider.pk) if provider is not None else None,
        created=created,
    )


@sensitive_variables("authorization", "body")
def handle_disconnect(authorization: str, body: bytes, client_address: str = "") -> int:
    """Turn off the Moodle sign-in provider and connector paired with a platform registration.

    The request only turns things off, so it needs no secrets and skips the key check. Every row it
    turns off is marked with ``disabled_by_platform_at``, which is what a later connect push
    re-enables. Rows that are already off keep their marker, so repeated notices change nothing.
    The registration itself stays enabled, so a later connect push needs no new approval.

    The sign-in provider is turned off only when the registration is approved and no other enabled
    registration uses it: an enabled registration may use a provider that another platform signs in
    with. A disabled registration signs nobody in, so a stale pointer to the provider, which a
    re-registration leaves behind, does not keep it on. Connectors are scoped to this registration
    and are always turned off.

    Args:
        authorization: The ``Authorization`` header value.
        body: The raw request body: a JSON object with ``"action": "disconnect"`` and a
            ``base_url`` that names the platform site.
        client_address: The caller's address, for the pre-authentication rate limit.

    Returns:
        How many login providers and connectors were turned off.

    Raises:
        ConnectError: For every refusal, with a stable code.
    """
    registration = _authenticate(authorization, body, client_address)
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise ConnectError("invalid_json") from None
    if not isinstance(data, dict):
        raise ConnectError("invalid_json")
    # Only a notice signed for this purpose is a disconnect. A connect push is refused here.
    if data.get("action") != "disconnect":
        raise ConnectError("invalid_payload")
    base_url = _text(data.get("base_url"), max_length=500)
    if base_url is None:
        raise ConnectError("invalid_payload")
    _issuer_base_url(base_url, registration)
    now = timezone.now()
    with transaction.atomic():
        locked = (
            LTIRegistration.objects.select_for_update(of=("self",))
            .select_related("login_provider")
            .get(pk=registration.pk)
        )
        if locked.source != LTIRegistration.Source.DYNAMIC:
            raise ConnectError("not_dynamic")
        provider_ids: list[str] = []
        provider = locked.login_provider
        # Only the legacy "moodle" provider is turned off. A "moodle_core" provider is not: its
        # OAuth client is created and managed by the Moodle site admin, not pushed by the plugin,
        # so a disconnect notice does not own it. An institutional SSO paired with the same
        # registration must keep working for everyone who signs in with it.
        if (
            locked.enabled
            and provider is not None
            and provider.kind == "moodle"
            and provider.enabled
            and not provider.lti_registrations.exclude(pk=locked.pk).filter(enabled=True).exists()
        ):
            provider.enabled = False
            provider.disabled_by_platform_at = now
            provider.save(update_fields=["enabled", "disabled_by_platform_at"])
            provider_ids.append(str(provider.pk))
        connector_ids: list[str] = []
        connectors = Connector.objects.filter(
            kind=Connector.Kind.MOODLE, registration=locked, enabled=True
        )
        for connector in connectors:
            connector.enabled = False
            connector.disabled_by_platform_at = now
            connector.save(update_fields=["enabled", "disabled_by_platform_at"])
            connector_ids.append(str(connector.pk))
        record(
            DISCONNECT_ACTION,
            locked,
            actor_kind=AuditEvent.ActorKind.PLATFORM_PUSH,
            ip_address=client_address or None,
            changes={
                "registration_id": locked.pk,
                "login_provider_ids": provider_ids,
                "connector_ids": connector_ids,
            },
        )
    logger.info("Accepted a disconnect push for registration %s", registration.pk)
    return len(provider_ids) + len(connector_ids)


def _json_object(body: bytes) -> dict[str, Any]:
    """Parse a request body that must be a JSON object.

    Args:
        body: The raw request body.

    Returns:
        The decoded object.

    Raises:
        ConnectError: ``invalid_json`` if the body is not a JSON object.
    """
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise ConnectError("invalid_json") from None
    if not isinstance(data, dict):
        raise ConnectError("invalid_json")
    return data


@sensitive_variables("authorization", "body")
def handle_nudge(authorization: str, body: bytes, client_address: str = "") -> int:
    """Queue the connector syncs that a platform says it needs after a membership change.

    The nudge only asks for a sync: it never changes a row, creates a course or touches a
    credential. A course nudge queues a sync of that tracked course. A cohort nudge carries no
    course, and it queues the connector's catalogue job, which refreshes site groups. Repeats
    collapse into the queued job (see ``request_nudge_sync``). The nudge is not audited: a busy
    site would fill the append-only log with changes that the sync records anyway.

    Args:
        authorization: The ``Authorization`` header value.
        body: The raw request body: ``{"action": "nudge", "base_url": ..., "reason": ...}`` with
            ``course_id`` (digits) for enrolment and group changes.
        client_address: The caller's address, for the pre-authentication rate limit.

    Returns:
        How many jobs were queued. Zero when no tracked course or connector matches.

    Raises:
        ConnectError: For every refusal, with a stable code.
    """
    registration = _authenticate(authorization, body, client_address, channel=NUDGE_CHANNEL)
    data = _json_object(body)
    if data.get("action") != "nudge":
        raise ConnectError("invalid_payload")
    base_url = _text(data.get("base_url"), max_length=500)
    reason = data.get("reason")
    if base_url is None or not isinstance(reason, str) or reason not in NUDGE_REASONS:
        raise ConnectError("invalid_payload")
    _issuer_base_url(base_url, registration)
    course_id = data.get("course_id")
    external_course_id: str | None = None
    if course_id is not None:
        external_course_id = _text(course_id, max_length=20)
        if external_course_id is None or not external_course_id.isdigit():
            raise ConnectError("invalid_payload")
    if reason != "cohort" and external_course_id is None:
        raise ConnectError("invalid_payload")
    if registration.source != LTIRegistration.Source.DYNAMIC:
        raise ConnectError("not_dynamic")
    if not registration.enabled:
        raise ConnectError("pending_approval")
    queued = 0
    connectors = Connector.objects.filter(
        kind=Connector.Kind.MOODLE, registration=registration, enabled=True
    )
    for connector in connectors:
        queued += request_nudge_sync(
            connector,
            external_course_id=external_course_id,
            refresh_site_groups=reason == "cohort",
        )
    logger.info("Accepted a %s nudge for registration %s", reason, registration.pk)
    return queued
