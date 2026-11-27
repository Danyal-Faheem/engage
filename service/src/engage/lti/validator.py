"""Native PyJWT validator for inbound LTI 1.3 id_token launches."""

from __future__ import annotations

import hmac
import json
import math
from datetime import datetime
from typing import Any

import jwt
import requests
from django.core.cache import cache
from django.http import HttpRequest
from django.utils import timezone

from engage.http_guard import (
    STREAM_CHUNK_SIZE,
    ResponseTooLarge,
    check_declared_length,
    read_capped_body,
)
from engage.lti.models import LTIDeployment, LTIRegistration, OIDCLoginAttempt

CLOCK_LEEWAY_SECONDS = 60
JWKS_CACHE_TIMEOUT = 300
JWKS_NEGATIVE_CACHE_TIMEOUT = 60
JWKS_REFETCH_COOLDOWN_SECONDS = 30

_KTY_ALLOWED_ALGS: dict[str, frozenset[str]] = {
    "RSA": frozenset({"RS256", "RS384", "RS512", "PS256", "PS384", "PS512"}),
    "EC": frozenset({"ES256", "ES384", "ES512"}),
}
_ALL_ALLOWED_ALGS: frozenset[str] = frozenset().union(*_KTY_ALLOWED_ALGS.values())


def _select_jwk(keys: list[Any], kid: str | None, alg: str) -> jwt.PyJWK | None:
    """Select a matching JWK with strict key-type and algorithm pinning.

    Args:
        keys: List of JWK dictionaries from a platform JWKS payload.
        kid: Key identifier from the JWT header, or None if omitted.
        alg: Signing algorithm from the JWT header.

    Returns:
        A validated ``jwt.PyJWK`` instance, or ``None`` if no safe match exists.
    """
    dict_keys = [key for key in keys if isinstance(key, dict)]
    if kid is None and len(dict_keys) > 1:
        return None

    candidates: list[dict[str, Any]] = []
    for key in dict_keys:
        if key.get("use", "sig") != "sig":
            continue
        kty = key.get("kty")
        if not isinstance(kty, str) or kty not in _KTY_ALLOWED_ALGS:
            continue
        if alg not in _KTY_ALLOWED_ALGS[kty]:
            continue
        key_alg = key.get("alg")
        if key_alg is not None and key_alg != alg:
            continue
        if kid is not None and key.get("kid") != kid:
            continue
        candidates.append(key)

    if not candidates:
        return None
    if kid is None and len(candidates) != 1:
        return None

    try:
        return jwt.PyJWK(candidates[0])
    except jwt.PyJWTError:
        return None


def _fetch_jwks(registration: LTIRegistration) -> list[Any]:
    """Fetch platform JWKS via ``_jwks_session(registration)`` enforcing size and JSON bounds."""
    from engage.lti.services import (
        JWKS_CONNECT_TIMEOUT,
        JWKS_MAX_BYTES,
        JWKS_READ_TIMEOUT,
        LTIValidationError,
        _jwks_session,
    )

    jwks_url = registration.jwks_url
    if not jwks_url:
        raise LTIValidationError("Registration has no JWKS URL.")

    session = _jwks_session(registration)
    try:
        response = session.get(
            jwks_url,
            headers={"Accept": "application/json"},
            timeout=(JWKS_CONNECT_TIMEOUT, JWKS_READ_TIMEOUT),
            stream=True,
            allow_redirects=False,
        )
        try:
            if not (200 <= response.status_code < 300):
                raise LTIValidationError(f"JWKS request failed with status {response.status_code}.")
            check_declared_length(response.headers.get("Content-Length"), JWKS_MAX_BYTES)
            if isinstance(response, requests.Response):
                consumed = bool(getattr(response, "_content_consumed", False))
                if consumed or response.raw is not None:
                    content = read_capped_body(
                        response.iter_content(STREAM_CHUNK_SIZE), JWKS_MAX_BYTES
                    )
                else:
                    raw_attr = getattr(response, "_content", b"")
                    raw_bytes = raw_attr if isinstance(raw_attr, bytes) else b""
                    if len(raw_bytes) > JWKS_MAX_BYTES:
                        raise LTIValidationError("JWKS response exceeds maximum size.")
                    content = raw_bytes
            elif isinstance(getattr(response, "content", None), bytes):
                raw_bytes = response.content
                if len(raw_bytes) > JWKS_MAX_BYTES:
                    raise LTIValidationError("JWKS response exceeds maximum size.")
                content = raw_bytes
            else:
                content = read_capped_body(response.iter_content(STREAM_CHUNK_SIZE), JWKS_MAX_BYTES)
        finally:
            if isinstance(response, requests.Response):
                if bool(getattr(response, "_content_consumed", False)) or response.raw is not None:
                    response.close()
            else:
                close = getattr(response, "close", None)
                if callable(close):
                    close()
    except LTIValidationError:
        raise
    except ResponseTooLarge as exc:
        raise LTIValidationError("JWKS response exceeds maximum size.") from exc
    except (requests.RequestException, ValueError) as exc:
        raise LTIValidationError("Unable to fetch platform JWKS.") from exc

    try:
        document = json.loads(content)
    except (ValueError, TypeError, RecursionError) as exc:
        raise LTIValidationError("JWKS response is not valid JSON.") from exc

    if not isinstance(document, dict) or not isinstance(document.get("keys"), list):
        raise LTIValidationError("JWKS document is missing a valid keys list.")
    return list(document["keys"])


def _resolve_jwk(registration: LTIRegistration, kid: str | None, alg: str) -> jwt.PyJWK:
    """Resolve the platform verification key using short-lived caching and refetch cooldown."""
    from engage.lti.services import LTIValidationError, _digest

    url_digest = _digest(registration.jwks_url.lower())
    cache_key = f"lti-launch-jwks:{registration.pk}:{url_digest}"
    miss_key = f"lti-launch-jwks:miss:{registration.pk}:{url_digest}:{_digest(kid or '')}:{alg}"
    cooldown_key = f"lti-launch-jwks:cooldown:{registration.pk}:{url_digest}"
    failure_cooldown_key = f"lti-launch-jwks:error:{registration.pk}:{url_digest}"

    cached_keys = cache.get(cache_key)
    if isinstance(cached_keys, list):
        jwk = _select_jwk(cached_keys, kid, alg)
        if jwk is not None:
            return jwk
        if cache.get(miss_key) or cache.get(cooldown_key) or cache.get(failure_cooldown_key):
            raise LTIValidationError("Signing key not found in cached JWKS.")
    elif cache.get(failure_cooldown_key):
        raise LTIValidationError("Platform JWKS endpoint temporarily unavailable.")

    try:
        keys = _fetch_jwks(registration)
    except LTIValidationError:
        cache.set(failure_cooldown_key, 1, JWKS_REFETCH_COOLDOWN_SECONDS)
        raise

    # Cache empty key sets too so repeated launches cannot bypass cache and amplify fetches.
    cache.set(cache_key, keys, JWKS_CACHE_TIMEOUT)
    if isinstance(cached_keys, list):
        # Cooldown applies only to kid/alg-miss refetches, preventing unknown-kid DoS amplification.
        cache.set(cooldown_key, 1, JWKS_REFETCH_COOLDOWN_SECONDS)

    jwk = _select_jwk(keys, kid, alg)
    if jwk is None:
        cache.set(miss_key, 1, JWKS_NEGATIVE_CACHE_TIMEOUT)
        raise LTIValidationError("No matching signing key found in JWKS.")
    return jwk


def validate_signed_launch(
    request: HttpRequest,
    registration: LTIRegistration,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate an inbound LTI 1.3 ``id_token`` directly using PyJWT.

    Args:
        request: Incoming HTTP POST request containing ``id_token`` and ``state``.
        registration: Active LTIRegistration resolved from the OIDC attempt.
        now: Optional reference timestamp for deterministic expiry checks in tests.

    Returns:
        Dictionary of verified JWT claims.

    Raises:
        ReplayError: If the matching OIDC attempt was already consumed.
        LTIValidationError: If header, signature, JWKS, OIDC state/nonce, or LTI claims fail.
    """
    from engage.lti.services import (
        CORRELATION_COOKIE,
        DEEP_LINKING_REQUEST_MESSAGE,
        DEEP_LINKING_SETTINGS_CLAIM,
        LTI_DEPLOYMENT_CLAIM,
        LTI_MESSAGE_TYPE_CLAIM,
        LTI_RESOURCE_LINK_CLAIM,
        LTI_ROLES_CLAIM,
        LTI_TARGET_CLAIM,
        LTI_VERSION_CLAIM,
        RESOURCE_LAUNCH_MESSAGE,
        LTIValidationError,
        ReplayError,
        _digest,
        correlation_matches,
    )

    id_token = request.POST.get("id_token", "")
    state = request.POST.get("state", "")
    if not isinstance(id_token, str) or not id_token or not isinstance(state, str) or not state:
        raise LTIValidationError("Missing id_token or state parameter.")

    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as exc:
        raise LTIValidationError("Malformed id_token header.") from exc

    if not isinstance(header, dict):
        raise LTIValidationError("Malformed id_token header.")

    alg = header.get("alg")
    if not isinstance(alg, str) or alg not in _ALL_ALLOWED_ALGS:
        raise LTIValidationError("Unsupported id_token algorithm.")

    raw_kid = header.get("kid")
    if "kid" in header and raw_kid is not None:
        if not isinstance(raw_kid, str) or not raw_kid.strip():
            raise LTIValidationError("Malformed id_token key id.")
        kid: str | None = raw_kid
    else:
        kid = None

    jwk = _resolve_jwk(registration, kid, alg)

    try:
        # Disable PyJWT wall-clock time checks so exp/iat/nbf validate uniformly against ``now``.
        claims = jwt.decode(
            id_token,
            jwk.key,
            algorithms=[alg],
            issuer=registration.issuer,
            audience=registration.client_id,
            options={
                "require": ["iss", "aud", "exp", "iat", "nonce", "sub"],
                "verify_iss": True,
                "verify_aud": True,
                "verify_exp": False,
                "verify_iat": False,
                "verify_nbf": False,
            },
        )
    except jwt.PyJWTError as exc:
        raise LTIValidationError("Invalid id_token signature or claims.") from exc

    if not isinstance(claims, dict):
        raise LTIValidationError("Invalid id_token payload.")

    if claims.get("iss") != registration.issuer:
        raise LTIValidationError("Issuer mismatch.")

    aud = claims.get("aud")
    if isinstance(aud, str):
        audiences = [aud]
    elif isinstance(aud, list) and all(isinstance(item, str) for item in aud):
        audiences = aud
    else:
        raise LTIValidationError("Invalid aud claim.")

    if registration.client_id not in audiences:
        raise LTIValidationError("Client ID missing from aud claim.")

    azp = claims.get("azp")
    if azp is not None and (not isinstance(azp, str) or azp != registration.client_id):
        raise LTIValidationError("Invalid azp claim.")
    if len(audiences) > 1 and azp != registration.client_id:
        raise LTIValidationError("Multi-audience token requires matching azp claim.")

    current_dt = now or timezone.now()
    current_ts = current_dt.timestamp()
    exp_val = claims.get("exp")
    iat_val = claims.get("iat")
    if isinstance(exp_val, bool) or not isinstance(exp_val, int | float):
        raise LTIValidationError("Invalid exp claim.")
    if isinstance(iat_val, bool) or not isinstance(iat_val, int | float):
        raise LTIValidationError("Invalid iat claim.")
    if not math.isfinite(float(exp_val)) or not math.isfinite(float(iat_val)):
        raise LTIValidationError("Non-finite exp or iat claim.")
    if float(exp_val) <= current_ts:
        raise LTIValidationError("id_token has expired.")
    if float(iat_val) > current_ts + CLOCK_LEEWAY_SECONDS:
        raise LTIValidationError("id_token issued_at is too far in the future.")
    if float(exp_val) <= float(iat_val):
        raise LTIValidationError("id_token exp must be after iat.")
    if "nbf" in claims:
        nbf_val = claims.get("nbf")
        if isinstance(nbf_val, bool) or not isinstance(nbf_val, int | float):
            raise LTIValidationError("Invalid nbf claim.")
        if not math.isfinite(float(nbf_val)):
            raise LTIValidationError("Non-finite nbf claim.")
        if float(nbf_val) > current_ts + CLOCK_LEEWAY_SECONDS:
            raise LTIValidationError("id_token is not yet valid.")

    nonce = claims.get("nonce")
    if not isinstance(nonce, str) or not nonce or len(nonce) > 512:
        raise LTIValidationError("Missing or invalid nonce claim.")

    attempt = (
        OIDCLoginAttempt.objects.filter(
            state_hash=_digest(state),
            registration=registration,
        )
        .order_by("-created_at")
        .first()
    )
    if attempt is None:
        raise LTIValidationError("Unknown OIDC login attempt.")
    if attempt.consumed_at is not None:
        raise ReplayError("OIDC login attempt has already been consumed.")
    if attempt.expires_at <= current_dt:
        raise LTIValidationError("OIDC login attempt has expired.")
    if not hmac.compare_digest(_digest(nonce), attempt.nonce_hash):
        raise LTIValidationError("Nonce mismatch.")
    if not correlation_matches(
        request.COOKIES.get(CORRELATION_COOKIE), attempt.browser_binding_hash
    ):
        raise LTIValidationError("Browser correlation cookie mismatch.")

    target_link_uri = claims.get(LTI_TARGET_CLAIM)
    if not isinstance(target_link_uri, str) or not target_link_uri or len(target_link_uri) > 2048:
        raise LTIValidationError("Missing or invalid target_link_uri claim.")
    if not hmac.compare_digest(target_link_uri, attempt.expected_target):
        raise LTIValidationError("target_link_uri mismatch.")

    roles = claims.get(LTI_ROLES_CLAIM)
    if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
        raise LTIValidationError("Missing or invalid roles claim.")

    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub or len(sub) > 512:
        raise LTIValidationError("Missing or invalid sub claim.")

    if claims.get(LTI_VERSION_CLAIM) != "1.3.0":
        raise LTIValidationError("Unsupported LTI version.")

    deployment_id = claims.get(LTI_DEPLOYMENT_CLAIM)
    if not isinstance(deployment_id, str) or not deployment_id or len(deployment_id) > 255:
        raise LTIValidationError("Missing or invalid deployment_id claim.")
    if not LTIDeployment.objects.filter(
        registration=registration, deployment_id=deployment_id
    ).exists():
        raise LTIValidationError("Unknown LTI deployment_id.")

    message_type = claims.get(LTI_MESSAGE_TYPE_CLAIM)
    if message_type not in (RESOURCE_LAUNCH_MESSAGE, DEEP_LINKING_REQUEST_MESSAGE):
        raise LTIValidationError("Unsupported LTI message_type.")

    if message_type == RESOURCE_LAUNCH_MESSAGE:
        resource_link = claims.get(LTI_RESOURCE_LINK_CLAIM)
        if not isinstance(resource_link, dict):
            raise LTIValidationError("Missing resource_link claim.")
        rl_id = resource_link.get("id")
        if not isinstance(rl_id, str) or not rl_id or len(rl_id) > 512:
            raise LTIValidationError("Missing or invalid resource_link.id claim.")
    elif message_type == DEEP_LINKING_REQUEST_MESSAGE:
        if not isinstance(claims.get(DEEP_LINKING_SETTINGS_CLAIM), dict):
            raise LTIValidationError("Missing deep_linking_settings claim.")

    return dict(claims)
