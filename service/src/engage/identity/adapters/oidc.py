"""Generic OpenID Connect (OIDC) Relying Party adapter."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Hashable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import jwt
from django.conf import settings
from django.utils.crypto import constant_time_compare

from engage.http_guard import GuardError, guarded_request, parse_target
from engage.identity.models import LoginProvider

from .base import LaunchSubjectCheck, OAuthExchangeError, Profile

if TYPE_CHECKING:
    from engage.lti.models import PendingLaunch

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 10.0
MAX_BODY_BYTES = 256 * 1024
DISCOVERY_CACHE_TTL_SECONDS = 600.0
JWKS_CACHE_TTL_SECONDS = 600.0
MAX_CACHE_ENTRIES = 256

ALLOWED_OIDC_ALGS: tuple[str, ...] = (
    "RS256",
    "RS384",
    "RS512",
    "ES256",
    "ES384",
    "ES512",
    "PS256",
    "PS384",
    "PS512",
)
_ALG_TO_KTY: dict[str, str] = {
    "RS256": "RSA",
    "RS384": "RSA",
    "RS512": "RSA",
    "PS256": "RSA",
    "PS384": "RSA",
    "PS512": "RSA",
    "ES256": "EC",
    "ES384": "EC",
    "ES512": "EC",
}


class OidcIdentityError(OAuthExchangeError):
    """Raised when OIDC discovery, token exchange, or ID token verification fails."""


@dataclass(frozen=True)
class OidcMetadata:
    """Validated OIDC provider discovery endpoints."""

    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    userinfo_endpoint: str | None = None


class _TTLCache:
    """Thread-safe bounded LRU+TTL in-memory cache."""

    def __init__(self, *, max_entries: int, ttl_seconds: float) -> None:
        self._max_entries = max_entries
        self._ttl_seconds = ttl_seconds
        self._lock = threading.Lock()
        self._entries: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()

    def get(self, key: Hashable) -> Any | None:
        """Return cached value if present and unexpired, else None."""
        now = time.monotonic()
        with self._lock:
            item = self._entries.get(key)
            if item is None:
                return None
            expires_at, value = item
            if now >= expires_at:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return value

    def set(self, key: Hashable, value: Any) -> None:
        """Store a value with TTL eviction and bounded capacity."""
        expires_at = time.monotonic() + self._ttl_seconds
        with self._lock:
            self._entries[key] = (expires_at, value)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        """Remove all entries from the cache."""
        with self._lock:
            self._entries.clear()


_discovery_cache = _TTLCache(
    max_entries=MAX_CACHE_ENTRIES,
    ttl_seconds=DISCOVERY_CACHE_TTL_SECONDS,
)
_jwks_cache = _TTLCache(
    max_entries=MAX_CACHE_ENTRIES,
    ttl_seconds=JWKS_CACHE_TTL_SECONDS,
)


def clear_oidc_caches() -> None:
    """Clear in-memory OIDC discovery and JWKS caches."""
    _discovery_cache.clear()
    _jwks_cache.clear()


def _allow_http() -> bool:
    """Return whether plain HTTP is permitted (DEBUG only)."""
    return bool(settings.DEBUG)


def _allow_private() -> bool:
    """Return whether private/loopback addresses are permitted (DEBUG override only)."""
    return bool(settings.DEBUG and getattr(settings, "ENGAGE_DR_ALLOW_PRIVATE_HOSTS", False))


def _guarded_json_request(
    method: str,
    url: str,
    *,
    data: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Perform a guarded HTTP request and decode a JSON object response.

    Args:
        method: HTTP method.
        url: Absolute endpoint URL.
        data: Optional form-urlencoded POST payload.
        headers: Optional extra request headers.

    Returns:
        Tuple of HTTP status code and decoded JSON dictionary (empty dict on non-200).

    Raises:
        OidcIdentityError: On SSRF guard refusal, transport failure, or malformed JSON.
    """
    req_headers = {"Accept": "application/json", **(headers or {})}
    body_bytes: bytes | None = None
    if data is not None:
        body_bytes = urlencode(data).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")

    try:
        resp = guarded_request(
            method,
            url,
            max_bytes=MAX_BODY_BYTES,
            headers=req_headers,
            body=body_bytes,
            allow_http=_allow_http(),
            allow_private=_allow_private(),
            timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
        )
    except GuardError as exc:
        raise OidcIdentityError(f"OIDC request failed ({exc.reason}).") from exc

    if resp.status_code != 200:
        return resp.status_code, {}

    try:
        payload = json.loads(resp.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise OidcIdentityError("OIDC provider returned invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise OidcIdentityError("OIDC provider returned an unexpected JSON structure.")
    return resp.status_code, payload


def _vet_endpoint_url(value: object, *, name: str) -> str:
    """Validate that a discovered endpoint URL is an acceptable HTTP(S) target."""
    if not isinstance(value, str) or not value.strip():
        raise OidcIdentityError(f"OIDC discovery metadata missing valid {name}.")
    endpoint = value.strip()
    try:
        parse_target(endpoint, allow_http=_allow_http())
    except GuardError as exc:
        raise OidcIdentityError(f"OIDC discovery {name} failed URL safety checks.") from exc
    return endpoint


def _clean_text(value: object) -> str:
    """Return stripped text without control characters, or an empty string."""
    if not isinstance(value, str):
        return ""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return ""
    return value.strip()


def _trusted_email(claims: dict[str, Any]) -> str | None:
    """Return email only when present and not explicitly unverified."""
    email = _clean_text(claims.get("email"))
    if not email:
        return None
    verified = claims.get("email_verified")
    if verified is not None and verified is not True:
        return None
    return email


def _extract_name(claims: dict[str, Any]) -> str:
    """Extract display name from standard OIDC name claims."""
    full_name = _clean_text(claims.get("name"))
    if full_name:
        return full_name
    given = _clean_text(claims.get("given_name"))
    family = _clean_text(claims.get("family_name"))
    return f"{given} {family}".strip()


def _validate_subject(raw_sub: object) -> str:
    """Validate immutable OIDC subject identifier without truncation."""
    if not isinstance(raw_sub, str):
        raise OidcIdentityError("OIDC id_token missing string sub claim.")
    if (
        not raw_sub.strip()
        or len(raw_sub) > 255
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_sub)
    ):
        raise OidcIdentityError("OIDC id_token has an invalid or overlong sub claim.")
    return raw_sub


class OidcIdentityAdapter:
    """Generic OIDC Authorization Code + PKCE + ID Token adapter."""

    uses_pkce = True

    def verify_launch_subject(self, profile: Profile, pending: PendingLaunch) -> LaunchSubjectCheck:
        """Require explicit confirmation for institutional OIDC first-time LTI linking.

        Args:
            profile: Sanitized user profile returned by OIDC.
            pending: Pending LTI launch awaiting binding.

        Returns:
            Always ``"confirm_required"`` because institutional OIDC subjects are distinct from
            LMS LTI subjects.
        """
        return "confirm_required"

    def __init__(self, provider: LoginProvider) -> None:
        """Initialize the OIDC adapter for a LoginProvider.

        Args:
            provider: Configured LoginProvider with ``kind == "oidc"``.
        """
        self.provider = provider

    @property
    def discovery_endpoint(self) -> str:
        """Return the configured or well-known OIDC discovery URL."""
        if self.provider.discovery_url:
            return self.provider.discovery_url
        return f"{self.provider.issuer.rstrip('/')}/.well-known/openid-configuration"

    def _get_metadata(self) -> OidcMetadata:
        """Fetch, validate, and cache OIDC provider discovery metadata."""
        discovery_url = self.discovery_endpoint
        cache_key = ("discovery", str(self.provider.pk), discovery_url, self.provider.issuer)
        cached = _discovery_cache.get(cache_key)
        if isinstance(cached, OidcMetadata):
            return cached

        status, data = _guarded_json_request("GET", discovery_url)
        if status != 200:
            raise OidcIdentityError(f"OIDC discovery endpoint returned HTTP {status}.")

        discovered_issuer = data.get("issuer")
        if not isinstance(discovered_issuer, str) or discovered_issuer != self.provider.issuer:
            raise OidcIdentityError("OIDC discovery issuer does not match configured issuer.")

        authorization_endpoint = _vet_endpoint_url(
            data.get("authorization_endpoint"), name="authorization_endpoint"
        )
        token_endpoint = _vet_endpoint_url(data.get("token_endpoint"), name="token_endpoint")
        jwks_uri = _vet_endpoint_url(data.get("jwks_uri"), name="jwks_uri")

        raw_userinfo = data.get("userinfo_endpoint")
        userinfo_endpoint: str | None = None
        if raw_userinfo is not None and raw_userinfo != "":
            userinfo_endpoint = _vet_endpoint_url(raw_userinfo, name="userinfo_endpoint")

        metadata = OidcMetadata(
            issuer=discovered_issuer,
            authorization_endpoint=authorization_endpoint,
            token_endpoint=token_endpoint,
            jwks_uri=jwks_uri,
            userinfo_endpoint=userinfo_endpoint,
        )
        _discovery_cache.set(cache_key, metadata)
        return metadata

    def _get_jwks(
        self, jwks_uri: str, *, force_refresh: bool = False
    ) -> tuple[dict[str, Any], bool]:
        """Fetch JWKS from cache or remote endpoint."""
        cache_key = ("jwks", str(self.provider.pk), jwks_uri)
        if not force_refresh:
            cached = _jwks_cache.get(cache_key)
            if isinstance(cached, dict) and isinstance(cached.get("keys"), list) and cached["keys"]:
                return cached, True

        status, data = _guarded_json_request("GET", jwks_uri)
        if status != 200:
            raise OidcIdentityError(f"OIDC JWKS endpoint returned HTTP {status}.")
        keys = data.get("keys")
        if not isinstance(keys, list) or not keys:
            raise OidcIdentityError("OIDC JWKS response contained no keys.")
        _jwks_cache.set(cache_key, data)
        return data, False

    @staticmethod
    def _find_signing_key(
        jwks: dict[str, Any],
        *,
        kid: str | None,
        expected_kty: str,
        alg: str,
    ) -> Any:
        """Find a matching JWK verification key consistent with header kid and algorithm."""
        keys = jwks.get("keys")
        if not isinstance(keys, list):
            return None
        if kid is None and len(keys) != 1:
            return None

        for key_dict in keys:
            if not isinstance(key_dict, dict):
                continue
            if kid is not None and key_dict.get("kid") != kid:
                continue
            if key_dict.get("kty") != expected_kty:
                continue
            use = key_dict.get("use")
            if use is not None and use != "sig":
                continue
            key_alg = key_dict.get("alg")
            if key_alg is not None and key_alg != alg:
                continue
            try:
                return jwt.PyJWK.from_dict(key_dict).key
            except jwt.PyJWTError:
                continue
        return None

    def _verify_id_token(
        self,
        id_token: str,
        jwks_uri: str,
        *,
        expected_nonce: str,
    ) -> dict[str, Any]:
        """Verify asymmetric signature and OIDC Core ID Token claims."""
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise OidcIdentityError("OIDC id_token header is malformed.") from exc

        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in ALLOWED_OIDC_ALGS:
            raise OidcIdentityError("OIDC id_token uses an unsupported signing algorithm.")
        expected_kty = _ALG_TO_KTY[alg]

        raw_kid = header.get("kid")
        if raw_kid is not None and (not isinstance(raw_kid, str) or not raw_kid):
            raise OidcIdentityError("OIDC id_token has an invalid kid header.")

        jwks, from_cache = self._get_jwks(jwks_uri, force_refresh=False)
        signing_key = self._find_signing_key(jwks, kid=raw_kid, expected_kty=expected_kty, alg=alg)
        if signing_key is None and from_cache:
            fresh_jwks, _ = self._get_jwks(jwks_uri, force_refresh=True)
            signing_key = self._find_signing_key(
                fresh_jwks, kid=raw_kid, expected_kty=expected_kty, alg=alg
            )
        if signing_key is None:
            raise OidcIdentityError("No matching signing key found in OIDC JWKS.")

        try:
            claims = jwt.decode(
                id_token,
                signing_key,
                algorithms=list(ALLOWED_OIDC_ALGS),
                issuer=self.provider.issuer,
                audience=self.provider.client_id,
                options={
                    "require": ["exp", "iss", "aud", "sub", "iat"],
                    "verify_nbf": True,
                },
                leeway=30,
            )
        except jwt.PyJWTError as exc:
            logger.info("OIDC id_token rejected: %s", type(exc).__name__)
            raise OidcIdentityError("OIDC id_token signature or claims check failed.") from exc

        aud_claim = claims.get("aud")
        azp_claim = claims.get("azp")
        if isinstance(aud_claim, list) and len(aud_claim) > 1:
            if not isinstance(azp_claim, str) or azp_claim != self.provider.client_id:
                raise OidcIdentityError("OIDC id_token multi-audience azp check failed.")
        elif "azp" in claims:
            if not isinstance(azp_claim, str) or azp_claim != self.provider.client_id:
                raise OidcIdentityError("OIDC id_token azp claim does not match client_id.")

        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not constant_time_compare(
            token_nonce, expected_nonce
        ):
            raise OidcIdentityError("OIDC id_token nonce mismatch.")

        _validate_subject(claims.get("sub"))
        return dict(claims)

    def _fetch_userinfo(
        self,
        userinfo_endpoint: str,
        access_token: str,
        expected_subject: str,
    ) -> dict[str, Any]:
        """Fetch optional userinfo claims and strictly enforce sub equality."""
        try:
            status, payload = _guarded_json_request(
                "GET",
                userinfo_endpoint,
                headers={"Authorization": f"Bearer {access_token}"},
            )
        except OidcIdentityError as exc:
            logger.warning("OIDC userinfo fetch failed: %s", exc)
            return {}
        if status != 200 or not payload:
            return {}
        userinfo_sub = payload.get("sub")
        if not isinstance(userinfo_sub, str) or userinfo_sub != expected_subject:
            raise OidcIdentityError("OIDC userinfo subject does not match id_token.")
        return payload

    def authorize_url(
        self,
        state: str,
        code_challenge: str,
        redirect_uri: str,
        nonce: str | None = None,
    ) -> str:
        """Build the OIDC authorization redirect URL with PKCE S256 and nonce.

        Args:
            state: Cryptographic state parameter.
            code_challenge: PKCE S256 code challenge.
            redirect_uri: Registered callback URL.
            nonce: Required cryptographic OIDC nonce.

        Returns:
            Fully qualified authorization URL.

        Raises:
            OidcIdentityError: If discovery fails or required security parameters are absent.
        """
        if not nonce:
            raise OidcIdentityError("OIDC authorization requires a nonce.")
        if not code_challenge:
            raise OidcIdentityError("OIDC authorization requires a PKCE code challenge.")

        metadata = self._get_metadata()
        scope_tokens = (self.provider.scopes.strip() or "openid profile email").split()
        if "openid" not in scope_tokens:
            scope_tokens = ["openid", *scope_tokens]

        parsed = urlsplit(metadata.authorization_endpoint)
        merged_query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        merged_query.update(
            {
                "client_id": self.provider.client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": " ".join(scope_tokens),
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                "nonce": nonce,
            }
        )
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(merged_query), ""))

    def exchange(
        self,
        code: str,
        code_verifier: str,
        redirect_uri: str,
        *,
        expected_nonce: str | None = None,
    ) -> Profile:
        """Exchange an authorization code and validate the OIDC ID Token.

        Args:
            code: Authorization code from the callback.
            code_verifier: PKCE code verifier matching the authorization challenge.
            redirect_uri: Callback URL used in the authorization request.
            expected_nonce: Required nonce stored for this attempt.

        Returns:
            Normalized user Profile.

        Raises:
            OidcIdentityError: If token exchange, ID Token verification, or UserInfo check fails.
        """
        if not expected_nonce:
            raise OidcIdentityError("OIDC token exchange requires expected_nonce.")
        if not code or not code_verifier:
            raise OidcIdentityError("OIDC token exchange requires code and code_verifier.")

        secret = self.provider.client_secret
        if (
            self.provider.client_secret_env or self.provider.client_secret_encrypted
        ) and not secret:
            raise OidcIdentityError("OIDC client secret is configured but could not be resolved.")

        metadata = self._get_metadata()
        token_payload = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": self.provider.client_id,
            "code_verifier": code_verifier,
        }
        if secret:
            token_payload["client_secret"] = secret

        status, token_data = _guarded_json_request(
            "POST",
            metadata.token_endpoint,
            data=token_payload,
        )
        if status != 200:
            logger.warning("OIDC token endpoint returned status %s", status)
            raise OidcIdentityError("OIDC provider rejected the authorization code.")

        id_token = token_data.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OidcIdentityError("OIDC token response did not contain an id_token.")

        claims = self._verify_id_token(
            id_token,
            metadata.jwks_uri,
            expected_nonce=expected_nonce,
        )
        subject = _validate_subject(claims["sub"])

        email = _trusted_email(claims)
        name = _extract_name(claims)
        username = _clean_text(claims.get("preferred_username"))

        access_token = token_data.get("access_token")
        if (
            metadata.userinfo_endpoint
            and isinstance(access_token, str)
            and access_token
            and (not email or not name)
        ):
            userinfo = self._fetch_userinfo(metadata.userinfo_endpoint, access_token, subject)
            if userinfo:
                if not email:
                    email = _trusted_email(userinfo)
                if not name:
                    name = _extract_name(userinfo)
                if not username:
                    username = _clean_text(userinfo.get("preferred_username"))

        if not username and email:
            username = email

        return Profile(
            external_user_id=subject,
            username=username,
            email=email,
            name=name,
        )
