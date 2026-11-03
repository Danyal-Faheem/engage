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
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from engage.connectors.models import Connector
from engage.connectors.services import request_sync, save_connector
from engage.http_guard import GuardError, ResponseTooLarge, guarded_request, origin_of
from engage.identity.models import LoginProvider
from engage.secret_store import SecretStoreError, encrypt, key_problem

from .models import ConnectAssertion, LTIRegistration

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 16 * 1024
MAX_ASSERTION_LIFETIME = timedelta(minutes=5)
CLOCK_LEEWAY_SECONDS = 30
RATE_LIMIT_ATTEMPTS = 10
RATE_LIMIT_ADDRESS_ATTEMPTS = 30
RATE_LIMIT_WINDOW_SECONDS = 60
JWKS_MAX_BYTES = 256 * 1024
JWKS_TIMEOUT = (3.0, 5.0)
MIN_JTI_LENGTH = 16
MAX_SECRET_LENGTH = 512

_ERRORS: dict[str, tuple[int, str]] = {
    "invalid_json": (400, "The body is not a JSON object."),
    "invalid_payload": (400, "The credentials in the body are missing or malformed."),
    "base_url_mismatch": (400, "base_url must be on the same origin as the registered platform."),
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
    """Count one attempt in a bucket and refuse past the limit.

    Args:
        bucket: Cache key suffix, for example a client address or a registration id.
        limit: Attempts allowed per window.

    Raises:
        ConnectError: ``rate_limited`` past ``limit`` per window.
    """
    key = f"lti-connect-attempts:{bucket}"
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


def _platform_key(registration: LTIRegistration, kid: str | None) -> Any:  # noqa: ANN401
    """Fetch the registration's JWKS through the SSRF guard and pick the signing key.

    Args:
        registration: The registration whose ``jwks_url`` is read.
        kid: Key id from the assertion header, if any.

    Returns:
        An RSA public key object.

    Raises:
        ConnectError: ``jwks_unavailable`` if the keys cannot be fetched, ``bad_signature`` if no
            key matches.
    """
    allow_private = bool(settings.DEBUG) and bool(
        getattr(settings, "ENGAGE_DR_ALLOW_PRIVATE_HOSTS", False)
    )
    try:
        response = guarded_request(
            "GET",
            registration.jwks_url,
            max_bytes=JWKS_MAX_BYTES,
            allow_http=bool(settings.DEBUG),
            allow_private=allow_private,
            timeout=JWKS_TIMEOUT,
        )
        if response.status_code >= 400:
            raise ConnectError("jwks_unavailable")
        keys = json.loads(response.body).get("keys", [])
        if not isinstance(keys, list):
            raise ValueError
    except (GuardError, ResponseTooLarge, ValueError, AttributeError, RecursionError, TypeError):
        raise ConnectError("jwks_unavailable") from None
    candidates = [
        key
        for key in keys
        if isinstance(key, dict)
        and key.get("kty") == "RSA"
        and key.get("use", "sig") == "sig"
        and (kid is None or key.get("kid") == kid)
    ]
    if kid is None and len(candidates) != 1:
        raise ConnectError("bad_signature")
    if not candidates:
        raise ConnectError("bad_signature")
    try:
        return jwt.PyJWK(candidates[0]).key
    except jwt.PyJWTError:
        raise ConnectError("bad_signature") from None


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


def _parse_credentials(body: bytes, registration: LTIRegistration) -> _Credentials:
    """Validate the body of a push.

    Args:
        body: The raw request body.
        registration: The authenticated registration; ``base_url`` must match its issuer origin.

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
    base_url = _text(data.get("base_url"), max_length=500)
    ws_token = _text(data.get("ws_token"), max_length=MAX_SECRET_LENGTH)
    if base_url is None or ws_token is None:
        raise ConnectError("invalid_payload")
    try:
        same = origin_of(base_url) == origin_of(registration.issuer)
    except ValueError:
        raise ConnectError("invalid_payload") from None
    if not same:
        raise ConnectError("base_url_mismatch")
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
    return _Credentials(base_url.rstrip("/"), site_name, ws_token, client_id, client_secret)


def _apply_provider(
    registration: LTIRegistration, credentials: _Credentials, name: str
) -> LoginProvider:
    """Create or update the Moodle login provider for a registration.

    Args:
        registration: The locked registration.
        credentials: Validated credentials with an OAuth client.
        name: Display name.

    Returns:
        The saved provider.

    Raises:
        ConnectError: ``connector_conflict`` if the registration is paired with another kind of
            provider or the client already belongs to a provider paired elsewhere.
    """
    provider = registration.login_provider
    if provider is not None and provider.kind != "moodle":
        raise ConnectError("connector_conflict")
    if provider is None:
        provider = LoginProvider.objects.filter(
            kind="moodle", base_url=credentials.base_url, client_id=credentials.oauth_client_id
        ).first()
        if provider is not None and provider.lti_registrations.exclude(pk=registration.pk).exists():
            raise ConnectError("connector_conflict")
    if provider is None:
        provider = LoginProvider(kind="moodle")
    provider.name = provider.name or name
    provider.base_url = credentials.base_url
    provider.client_id = credentials.oauth_client_id
    if provider._state.adding:
        provider.enabled = True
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
) -> tuple[Connector, bool]:
    """Create or update the Moodle connector for a registration.

    Args:
        registration: The locked registration.
        credentials: Validated credentials.
        provider: The paired login provider, if any.
        name: Display name.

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
        if connector is not None and connector.registration_id not in (None, registration.pk):
            raise ConnectError("connector_conflict")
    created = connector is None
    if connector is None:
        connector = Connector(kind=Connector.Kind.MOODLE, name=name)
    connector.base_url = credentials.base_url
    connector.registration = registration
    if provider is not None:
        connector.login_provider = provider
    if created:
        connector.enabled = True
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
    if len(body) > MAX_BODY_BYTES:
        raise ConnectError("too_large")
    # Pre-authentication limit per caller address: it bounds junk assertions and the JWKS fetches
    # they would trigger, without letting a stranger lock the real platform out.
    _rate_limit(f"addr:{client_address or 'unknown'}", RATE_LIMIT_ADDRESS_ATTEMPTS)
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise ConnectError("missing_assertion")
    issuer, audience = _peek_claims(token)
    registration = LTIRegistration.objects.filter(issuer=issuer, client_id=audience).first()
    if registration is None:
        raise ConnectError("invalid_assertion")
    jti, expires_at = _verify_assertion(token, registration, body)
    _rate_limit(f"reg:{registration.pk}", RATE_LIMIT_ATTEMPTS)
    try:
        with transaction.atomic():
            ConnectAssertion.objects.create(
                registration=registration,
                jti_hash=_digest(jti),
                expires_at=expires_at,
            )
    except IntegrityError:
        raise ConnectError("replayed") from None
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
        try:
            provider = (
                _apply_provider(locked, credentials, name) if credentials.oauth_client_id else None
            )
            connector, created = _apply_connector(locked, credentials, provider, name)
        except SecretStoreError as err:
            raise ConnectError(err.code if err.code in _ERRORS else "secrets_key_invalid") from None
        transaction.on_commit(lambda: _queue_sync(connector))
    logger.info("Accepted a connect push for registration %s", registration.pk)
    return ConnectResult(
        connector_id=str(connector.pk),
        login_provider_id=str(provider.pk) if provider is not None else None,
        created=created,
    )
