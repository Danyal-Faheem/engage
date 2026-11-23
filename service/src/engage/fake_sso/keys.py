"""Ephemeral key/certificate caching, state store, and security helpers for fake_sso."""

from __future__ import annotations

import ipaddress
import json
import os
import secrets
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from django.conf import settings
from django.http import HttpRequest
from jwt.algorithms import RSAAlgorithm

from engage.identity.models import SAMLProviderConfig
from engage.identity.saml import build_sp_urls
from engage.lti.services import PublicUrlNotConfiguredError

OIDC_CLIENT_ID = "fake-sso-oidc-client"
OIDC_CLIENT_SECRET = "fake-sso-oidc-secret"
OIDC_KEY_ID = "fake-sso-oidc-key-1"

STATE_TTL_SECONDS = 600
_DEFAULT_PORTS = {"http": 80, "https": 443}
_STATE_LOCK = threading.Lock()
_KEY_LOCK = threading.Lock()

PERSONAS: dict[str, dict[str, str]] = {
    "student": {
        "label": "Campus Student",
        "sub": "sso-campus-student-1001",
        "username": "campus.student",
        "email": "campus.student@campus.edu",
        "name": "Jordan Campus",
    },
    "faculty": {
        "label": "Campus Faculty",
        "sub": "sso-campus-faculty-1002",
        "username": "campus.faculty",
        "email": "campus.faculty@campus.edu",
        "name": "Dr. Morgan Faculty",
    },
}


def fake_sso_dir() -> Path:
    """Return the ephemeral directory inside ``settings.BASE_DIR`` for fake_sso material.

    Returns:
        Path to ``<BASE_DIR>/fake_sso``.
    """
    return Path(settings.BASE_DIR) / "fake_sso"


def ensure_oidc_key() -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    """Load or generate and cache the ephemeral RSA signing key and public JWK for OIDC.

    Returns:
        Tuple of ``(RSAPrivateKey, public JWK dict)``.
    """
    with _KEY_LOCK:
        target_dir = fake_sso_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        key_path = target_dir / "oidc_rsa_private.pem"
        if key_path.is_file():
            loaded = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
            assert isinstance(loaded, rsa.RSAPrivateKey)
            private_key = loaded
        else:
            private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            pem_bytes = private_key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            _atomic_write_bytes(key_path, pem_bytes)

        jwk: dict[str, Any] = RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
        jwk.update({"kid": OIDC_KEY_ID, "kty": "RSA", "use": "sig", "alg": "RS256"})
        return private_key, jwk


def ensure_saml_key_and_cert() -> tuple[str, str]:
    """Load or generate and cache the ephemeral SAML IdP RSA key and self-signed X.509 cert.

    Returns:
        Tuple of ``(private_key_pem, cert_pem)``.
    """
    with _KEY_LOCK:
        target_dir = fake_sso_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        key_path = target_dir / "saml_idp_private.pem"
        cert_path = target_dir / "saml_idp_cert.pem"
        if key_path.is_file() and cert_path.is_file():
            return key_path.read_text("ascii"), cert_path.read_text("ascii")

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.now(tz=UTC)
        subject = issuer = x509.Name(
            [x509.NameAttribute(NameOID.COMMON_NAME, "fake-sso-idp.local")]
        )
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=30))
            .sign(key, hashes.SHA256())
        )
        key_pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("ascii")
        cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
        _atomic_write_bytes(key_path, key_pem.encode("ascii"))
        _atomic_write_bytes(cert_path, cert_pem.encode("ascii"))
        return key_pem, cert_pem


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write bytes atomically via a sibling temporary file."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _load_state() -> dict[str, dict[str, Any]]:
    """Read the ephemeral OIDC state JSON from ``fake_sso_dir()``, pruning expired records."""
    state_path = fake_sso_dir() / "oidc_state.json"
    if not state_path.is_file():
        return {"codes": {}, "tokens": {}}
    try:
        raw = json.loads(state_path.read_text("utf-8"))
    except (OSError, ValueError):
        return {"codes": {}, "tokens": {}}
    if not isinstance(raw, dict):
        return {"codes": {}, "tokens": {}}

    now = time.time()
    codes = {
        k: v
        for k, v in (raw.get("codes") or {}).items()
        if isinstance(k, str) and isinstance(v, dict) and float(v.get("exp", 0)) > now
    }
    tokens = {
        k: v
        for k, v in (raw.get("tokens") or {}).items()
        if isinstance(k, str) and isinstance(v, dict) and float(v.get("exp", 0)) > now
    }
    return {"codes": codes, "tokens": tokens}


def _save_state(state: dict[str, dict[str, Any]]) -> None:
    """Persist the ephemeral OIDC state JSON inside ``fake_sso_dir()``."""
    target_dir = fake_sso_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_bytes(
        target_dir / "oidc_state.json",
        json.dumps(state).encode("utf-8"),
    )


def store_auth_code(code: str, payload: dict[str, Any]) -> None:
    """Persist a single-use OIDC authorization code payload with TTL.

    Args:
        code: Authorization code string.
        payload: Metadata bound to the authorization request (nonce, PKCE, persona, etc.).
    """
    with _STATE_LOCK:
        state = _load_state()
        state["codes"][code] = {**payload, "exp": time.time() + STATE_TTL_SECONDS}
        _save_state(state)


def consume_auth_code(code: str) -> dict[str, Any] | None:
    """Atomically pop and return an unexpired OIDC authorization code payload.

    Args:
        code: Authorization code presented at the token endpoint.

    Returns:
        Stored payload dictionary if found and unexpired, else None.
    """
    if not code:
        return None
    with _STATE_LOCK:
        state = _load_state()
        matched_key = next(
            (key for key in state["codes"] if secrets.compare_digest(key, code)),
            None,
        )
        if matched_key is None:
            return None
        record = state["codes"].pop(matched_key)
        _save_state(state)
        return record


def store_access_token(token: str, persona_key: str) -> None:
    """Persist an issued OIDC Bearer access token mapped to its persona key.

    Args:
        token: Opaque Bearer token string.
        persona_key: Key in ``PERSONAS``.
    """
    with _STATE_LOCK:
        state = _load_state()
        state["tokens"][token] = {
            "persona": persona_key,
            "exp": time.time() + STATE_TTL_SECONDS,
        }
        _save_state(state)


def resolve_access_token(token: str) -> str | None:
    """Resolve an unexpired Bearer access token to its persona key in constant time.

    Args:
        token: Raw Bearer token from the Authorization header.

    Returns:
        Persona key if valid and unexpired, else None.
    """
    if not token:
        return None
    with _STATE_LOCK:
        state = _load_state()
        for stored_token, record in state["tokens"].items():
            if secrets.compare_digest(stored_token, token):
                persona = record.get("persona")
                return persona if isinstance(persona, str) else None
    return None


def _extract_hostname(host_header: str) -> str:
    """Extract a normalized lowercase hostname from a Host header (handles bracketed IPv6)."""
    if not host_header:
        return ""
    try:
        return (urlsplit(f"//{host_header}").hostname or "").lower()
    except ValueError:
        return ""


def _is_loopback_or_test_host(host: str) -> bool:
    """Return True for localhost, testserver, or loopback IP literals."""
    if host in {"localhost", "testserver"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_valid_redirect_uri(value: str, *, request: HttpRequest | None = None) -> bool:
    """Validate an OAuth/OIDC ``redirect_uri`` against open-redirect and XSS schemes.

    Allows only single-slash relative paths without ``//``, or valid http(s) URLs (no userinfo,
    fragments, backslashes, or control chars). When ``request`` is supplied, absolute redirect
    targets are restricted to the request host, loopback/``testserver`` hosts, or
    ``ENGAGE_PUBLIC_BASE_URL``'s host.

    Args:
        value: Raw ``redirect_uri`` string.
        request: Optional incoming HTTP request used to constrain absolute redirect hosts.

    Returns:
        True if safe for redirect targets, False otherwise.
    """
    if (
        not value
        or len(value) > 2048
        or "#" in value
        or any(ord(ch) <= 0x20 or ord(ch) == 0x7F or ch == "\\" for ch in value)
    ):
        return False
    if value.startswith("/"):
        return not value.startswith("//")
    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme.lower() not in _DEFAULT_PORTS:
        return False
    if not parsed.netloc or not parsed.hostname or port == 0:
        return False
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return False
    if parsed.fragment:
        return False

    if request is not None:
        target_host = parsed.hostname.lower()
        request_host = _extract_hostname(request.get_host())
        public_base = str(getattr(settings, "ENGAGE_PUBLIC_BASE_URL", "") or "").strip()
        public_host = (urlsplit(public_base).hostname or "").lower() if public_base else ""
        if (
            not _is_loopback_or_test_host(target_host)
            and target_host != request_host
            and (not public_host or target_host != public_host)
        ):
            return False

    return True


def is_allowed_acs_url(request: HttpRequest, acs_url: str) -> bool:
    """Validate a SAML ``AssertionConsumerServiceURL`` against same-host or configured SP ACS URLs.

    Args:
        request: Incoming HTTP request to the fake SAML IdP.
        acs_url: Candidate ACS URL parsed from the AuthnRequest.

    Returns:
        True when ``acs_url`` is a safe absolute http(s) URL matching either the request host
        or an explicitly configured enabled ``SAMLProviderConfig`` ACS URL.
    """
    if not acs_url or acs_url.startswith("/") or not is_valid_redirect_uri(acs_url):
        return False

    try:
        parsed = urlparse(acs_url)
        acs_host = (parsed.hostname or "").lower()
    except ValueError:
        return False

    request_host = _extract_hostname(request.get_host())
    if acs_host and request_host and acs_host == request_host:
        return True

    for config in SAMLProviderConfig.objects.filter(provider__enabled=True).select_related(
        "provider"
    ):
        try:
            _, configured_acs = build_sp_urls(config)
        except PublicUrlNotConfiguredError:
            continue
        if secrets.compare_digest(acs_url, configured_acs):
            return True

    return False
