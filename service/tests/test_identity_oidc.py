"""Tests for Milestone 10.1: identity schema, shared login flows, and generic OIDC adapter."""

from __future__ import annotations

import hashlib
import io
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db import IntegrityError, transaction
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from engage.http_guard import REASON_HOST_REFUSED, GuardedResponse, GuardError
from engage.identity.adapters import get_adapter
from engage.identity.adapters.base import OAuthExchangeError, Profile
from engage.identity.adapters.oidc import (
    OidcIdentityAdapter,
    OidcIdentityError,
    clear_oidc_caches,
)
from engage.identity.flows import complete_provider_login
from engage.identity.models import LoginProvider, OAuthAttempt, validate_secret_env_name
from engage.lti.models import (
    LaunchGrant,
    LTIContext,
    LTIDeployment,
    LTIIdentity,
    LTIRegistration,
    PendingLaunch,
)
from engage.lti.provider_sites import provider_matches_registration_for_transfer
from engage.lti.services import CORRELATION_COOKIE, _digest

User = get_user_model()


def _rsa_jwk(kid: str = "rsa-key-1") -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    jwk["kid"] = kid
    jwk["use"] = "sig"
    jwk["alg"] = "RS256"
    return private_key, jwk


def _ec_jwk(kid: str = "ec-key-1") -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk = ECAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    jwk["kid"] = kid
    jwk["use"] = "sig"
    jwk["alg"] = "ES256"
    return private_key, jwk


def _json_response(payload: dict[str, Any], status_code: int = 200) -> GuardedResponse:
    return GuardedResponse(
        status_code=status_code,
        body=json.dumps(payload).encode("utf-8"),
        headers={"content-type": "application/json"},
    )


def _oidc_provider(
    *,
    issuer: str = "https://idp.example.edu",
    client_id: str = "engage-oidc-client",
    client_secret_env: str = "",
    discovery_url: str = "",
    scopes: str = "",
) -> LoginProvider:
    return LoginProvider.objects.create(
        kind="oidc",
        name="Campus SSO",
        issuer=issuer,
        discovery_url=discovery_url,
        scopes=scopes,
        client_id=client_id,
        client_secret_env=client_secret_env,
        enabled=True,
    )


@pytest.fixture(autouse=True)
def _reset_oidc_caches() -> None:
    clear_oidc_caches()


# -----------------------------------------------------------------------------
# 1. Schema, Constraints, and Model Validation
# -----------------------------------------------------------------------------


def test_validate_secret_env_name_custom_field_name() -> None:
    """validate_secret_env_name attaches errors to the requested field_name."""
    with pytest.raises(ValidationError) as exc_info:
        validate_secret_env_name("invalid-name", field_name="sp_private_key_env")
    assert "sp_private_key_env" in exc_info.value.message_dict

    with pytest.raises(ValidationError) as exc_info:
        validate_secret_env_name("DJANGO_SECRET_KEY", field_name="sp_private_key_env")
    assert "sp_private_key_env" in exc_info.value.message_dict

    with pytest.raises(ValidationError) as exc_info:
        validate_secret_env_name("saml_sp_key", field_name="sp_private_key_env")
    assert "sp_private_key_env" in exc_info.value.message_dict

    assert (
        validate_secret_env_name("  SAML_SP_KEY  ", field_name="sp_private_key_env")
        == "SAML_SP_KEY"
    )


@pytest.mark.django_db
def test_login_provider_constraints_lms_vs_oidc_vs_saml() -> None:
    """Verify scoped unique constraints and kind-aware check constraints."""
    # LMS requires non-blank base_url and client_id
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            LoginProvider.objects.create(
                kind="openedx",
                name="Bad LMS",
                base_url="",
                client_id="c1",
                client_secret_env="LMS_SECRET",
            )

    # OIDC requires non-blank issuer and client_id, allows blank base_url
    oidc1 = _oidc_provider(issuer="https://idp.example.edu/", client_id="client-a")
    assert oidc1.base_url == ""
    assert oidc1.site_summary == "https://idp.example.edu/"

    with transaction.atomic():
        with pytest.raises(IntegrityError):
            LoginProvider.objects.create(
                kind="oidc",
                name="Missing Issuer",
                issuer="",
                client_id="client-b",
            )

    # OIDC uniqueness is scoped to (issuer, client_id)
    with transaction.atomic():
        with pytest.raises(IntegrityError):
            _oidc_provider(issuer="https://idp.example.edu/", client_id="client-a")

    # Different client_id on same issuer is allowed
    oidc2 = _oidc_provider(issuer="https://idp.example.edu/", client_id="client-b")
    assert oidc2.pk != oidc1.pk

    # SAML allows blank base_url, issuer, and client_id, and forbids secrets
    saml1 = LoginProvider.objects.create(kind="saml", name="Campus SAML 1")
    saml2 = LoginProvider.objects.create(kind="saml", name="Campus SAML 2")
    assert saml1.pk != saml2.pk

    with transaction.atomic():
        with pytest.raises(IntegrityError):
            LoginProvider.objects.create(
                kind="saml",
                name="Bad SAML",
                client_secret_env="SHOULD_FAIL",
            )


@pytest.mark.django_db
def test_login_provider_clean_kind_aware_rules() -> None:
    """Verify clean() rules for trailing-slash issuer, HTTPS, scopes, and SAML secrets."""
    # Trailing slash preserved on OIDC issuer; scopes defaulted ONLY on OIDC
    oidc = LoginProvider(
        kind="oidc",
        name="Auth0 Tenant",
        issuer="  https://tenant.auth0.com/  ",
        client_id="client-1",
    )
    oidc.clean()
    assert oidc.issuer == "https://tenant.auth0.com/"
    assert oidc.scopes == "openid profile email"

    # LMS scopes stay empty and base_url strips trailing slash
    lms = LoginProvider(
        kind="openedx",
        name="LMS",
        base_url="https://lms.example.edu/",
        client_id="lms-client",
        client_secret_env="LMS_SECRET",
    )
    lms.clean()
    assert lms.base_url == "https://lms.example.edu"
    assert lms.scopes == ""

    # OIDC scopes without openid rejected
    oidc.scopes = "profile email"
    with pytest.raises(ValidationError) as exc_info:
        oidc.clean()
    assert "scopes" in exc_info.value.message_dict

    # Non-loopback HTTP rejected when DEBUG=False, loopback HTTP allowed
    with override_settings(DEBUG=False):
        http_oidc = LoginProvider(
            kind="oidc",
            name="Insecure OIDC",
            issuer="http://idp.example.edu",
            client_id="c1",
        )
        with pytest.raises(ValidationError) as exc_info:
            http_oidc.clean()
        assert "issuer" in exc_info.value.message_dict

        loopback_oidc = LoginProvider(
            kind="oidc",
            name="Local Keycloak",
            issuer="http://127.0.0.1:8080/realms/campus",
            discovery_url="http://localhost:8080/realms/campus/.well-known/openid-configuration",
            client_id="c1",
        )
        loopback_oidc.clean()

    # SAML clean() rejects client_secret_env and client_secret_encrypted
    saml = LoginProvider(kind="saml", name="SAML", client_secret_env="SAML_BAD")
    with pytest.raises(ValidationError) as exc_info:
        saml.clean()
    assert "client_secret_env" in exc_info.value.message_dict


@pytest.mark.django_db
def test_get_adapter_registry_and_oauth_attempt_nonce() -> None:
    """Verify get_adapter for oidc/saml and OAuthAttempt.nonce persistence."""
    oidc = _oidc_provider()
    assert isinstance(get_adapter(oidc), OidcIdentityAdapter)

    saml = LoginProvider.objects.create(kind="saml", name="Campus SAML")
    with pytest.raises(NotImplementedError):
        get_adapter(saml)

    attempt = OAuthAttempt.objects.create(
        provider=oidc,
        state_hash="a" * 64,
        code_verifier="v" * 64,
        nonce="nonce-xyz-123",
        session_binding="b" * 64,
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    attempt.refresh_from_db()
    assert attempt.nonce == "nonce-xyz-123"


# -----------------------------------------------------------------------------
# 2. OidcIdentityAdapter Discovery, JWKS, ID Token, and UserInfo Validation
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_oidc_adapter_happy_path_rs256_and_trailing_slash_issuer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify OIDC authorize_url and exchange with RS256 and trailing-slash issuer."""
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "top-secret-oidc")
    provider = _oidc_provider(
        issuer="https://tenant.auth0.com/",
        client_secret_env="OIDC_CLIENT_SECRET",
    )
    private_key, jwk = _rsa_jwk("k1")

    discovery = {
        "issuer": "https://tenant.auth0.com/",
        "authorization_endpoint": "https://tenant.auth0.com/authorize",
        "token_endpoint": "https://tenant.auth0.com/oauth/token",
        "jwks_uri": "https://tenant.auth0.com/.well-known/jwks.json",
    }
    now = datetime.now(tz=UTC)
    id_token = jwt.encode(
        {
            "iss": "https://tenant.auth0.com/",
            "sub": "auth0|user-42",
            "aud": "engage-oidc-client",
            "azp": "engage-oidc-client",
            "exp": int((now + timedelta(minutes=5)).timestamp()),
            "iat": int(now.timestamp()),
            "nonce": "nonce-123",
            "email": "student@example.edu",
            "email_verified": True,
            "name": "Ada Lovelace",
            "preferred_username": "adal",
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "k1"},
    )

    seen_calls: list[tuple[str, str, bytes | None]] = []

    def fake_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        seen_calls.append((method, url, kwargs.get("body")))
        if url == "https://tenant.auth0.com/.well-known/openid-configuration":
            return _json_response(discovery)
        if url == "https://tenant.auth0.com/oauth/token":
            return _json_response({"access_token": "tok-1", "id_token": id_token})
        if url == "https://tenant.auth0.com/.well-known/jwks.json":
            return _json_response({"keys": [jwk]})
        raise AssertionError(f"Unexpected URL: {url}")

    with patch("engage.identity.adapters.oidc.guarded_request", side_effect=fake_guarded):
        adapter = OidcIdentityAdapter(provider)
        auth_url = adapter.authorize_url(
            "state-abc",
            "challenge-def",
            "https://engage.example.edu/auth/callback/1/",
            nonce="nonce-123",
        )
        qs = parse_qs(urlsplit(auth_url).query)
        assert qs["response_type"] == ["code"]
        assert qs["scope"] == ["openid profile email"]
        assert qs["nonce"] == ["nonce-123"]
        assert qs["code_challenge"] == ["challenge-def"]
        assert qs["code_challenge_method"] == ["S256"]

        profile = adapter.exchange(
            "code-999",
            "verifier-xyz",
            "https://engage.example.edu/auth/callback/1/",
            expected_nonce="nonce-123",
        )

    assert profile == Profile(
        external_user_id="auth0|user-42",
        username="adal",
        email="student@example.edu",
        name="Ada Lovelace",
    )
    token_call = next(c for c in seen_calls if c[1].endswith("/oauth/token"))
    assert b"client_secret=top-secret-oidc" in (token_call[2] or b"")


@pytest.mark.django_db
def test_oidc_adapter_es256_public_pkce_and_userinfo_enrichment() -> None:
    """Verify ES256 public PKCE (no secret) and UserInfo enrichment when claims are absent."""
    provider = _oidc_provider(
        issuer="https://idp.example.edu",
        client_secret_env="",
        discovery_url="https://idp.example.edu/custom-discovery",
        scopes="openid email",
    )
    private_key, jwk = _ec_jwk("ec-1")
    discovery = {
        "issuer": "https://idp.example.edu",
        "authorization_endpoint": "https://idp.example.edu/auth",
        "token_endpoint": "https://idp.example.edu/token",
        "jwks_uri": "https://idp.example.edu/jwks",
        "userinfo_endpoint": "https://idp.example.edu/userinfo",
    }
    now = datetime.now(tz=UTC)
    id_token = jwt.encode(
        {
            "iss": "https://idp.example.edu",
            "sub": "campus-sub-7",
            "aud": "engage-oidc-client",
            "exp": int((now + timedelta(minutes=5)).timestamp()),
            "iat": int(now.timestamp()),
            "nonce": "n-es256",
        },
        private_key,
        algorithm="ES256",
        headers={"kid": "ec-1"},
    )

    def fake_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        if url == "https://idp.example.edu/custom-discovery":
            return _json_response(discovery)
        if url == "https://idp.example.edu/token":
            assert b"client_secret=" not in (kwargs.get("body") or b"")
            return _json_response({"access_token": "at-es256", "id_token": id_token})
        if url == "https://idp.example.edu/jwks":
            return _json_response({"keys": [jwk]})
        if url == "https://idp.example.edu/userinfo":
            return _json_response(
                {
                    "sub": "campus-sub-7",
                    "email": "grace@example.edu",
                    "email_verified": True,
                    "given_name": "Grace",
                    "family_name": "Hopper",
                }
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with patch("engage.identity.adapters.oidc.guarded_request", side_effect=fake_guarded):
        adapter = OidcIdentityAdapter(provider)
        profile = adapter.exchange(
            "code-1",
            "verifier-1",
            "https://engage.example.edu/auth/callback/1/",
            expected_nonce="n-es256",
        )

    assert profile == Profile(
        external_user_id="campus-sub-7",
        username="grace@example.edu",
        email="grace@example.edu",
        name="Grace Hopper",
    )


@pytest.mark.django_db
def test_oidc_adapter_ssrf_and_discovered_endpoint_validation() -> None:
    """Verify SSRF refusal and discovered endpoint HTTP/issuer mismatch rejections."""
    provider = _oidc_provider(issuer="https://idp.example.edu")
    adapter = OidcIdentityAdapter(provider)

    # SSRF private host refusal from guarded_request
    with (
        patch(
            "engage.identity.adapters.oidc.guarded_request",
            side_effect=GuardError(REASON_HOST_REFUSED),
        ),
        pytest.raises(OidcIdentityError, match="host_refused"),
    ):
        adapter.authorize_url("s", "c", "https://engage.example.edu/cb", nonce="n")

    # Discovered issuer trailing-slash mismatch
    clear_oidc_caches()
    bad_issuer_meta = {
        "issuer": "https://idp.example.edu/",
        "authorization_endpoint": "https://idp.example.edu/auth",
        "token_endpoint": "https://idp.example.edu/token",
        "jwks_uri": "https://idp.example.edu/jwks",
    }
    with (
        patch(
            "engage.identity.adapters.oidc.guarded_request",
            return_value=_json_response(bad_issuer_meta),
        ),
        pytest.raises(OidcIdentityError, match="issuer does not match"),
    ):
        adapter.authorize_url("s", "c", "https://engage.example.edu/cb", nonce="n")

    # Discovered plain-HTTP endpoint refused when DEBUG=False
    clear_oidc_caches()
    http_endpoint_meta = {
        "issuer": "https://idp.example.edu",
        "authorization_endpoint": "http://idp.example.edu/auth",
        "token_endpoint": "https://idp.example.edu/token",
        "jwks_uri": "https://idp.example.edu/jwks",
    }
    with (
        override_settings(DEBUG=False),
        patch(
            "engage.identity.adapters.oidc.guarded_request",
            return_value=_json_response(http_endpoint_meta),
        ),
        pytest.raises(OidcIdentityError, match="URL safety checks"),
    ):
        adapter.authorize_url("s", "c", "https://engage.example.edu/cb", nonce="n")


@pytest.mark.django_db
def test_oidc_adapter_rejects_alg_none_and_hs256() -> None:
    """Verify alg=none and symmetric HS256 tokens are rejected before signature verification."""
    provider = _oidc_provider(issuer="https://idp.example.edu")
    _, jwk = _rsa_jwk("k1")
    discovery = {
        "issuer": "https://idp.example.edu",
        "authorization_endpoint": "https://idp.example.edu/auth",
        "token_endpoint": "https://idp.example.edu/token",
        "jwks_uri": "https://idp.example.edu/jwks",
    }
    now = datetime.now(tz=UTC)
    base_claims = {
        "iss": "https://idp.example.edu",
        "sub": "user-1",
        "aud": "engage-oidc-client",
        "exp": int((now + timedelta(minutes=5)).timestamp()),
        "iat": int(now.timestamp()),
        "nonce": "nonce-1",
    }

    none_token = jwt.encode(base_claims, key="", algorithm="none")  # type: ignore[arg-type]
    hs256_token = jwt.encode(
        base_claims, key="shared-secret-key-at-least-32-bytes!", algorithm="HS256"
    )

    for bad_token in (none_token, hs256_token):
        clear_oidc_caches()

        def fake_guarded(
            method: str, url: str, _tok: str = bad_token, **kwargs: Any
        ) -> GuardedResponse:
            if url.endswith("openid-configuration"):
                return _json_response(discovery)
            if url.endswith("/token"):
                return _json_response({"id_token": _tok})
            if url.endswith("/jwks"):
                return _json_response({"keys": [jwk]})
            raise AssertionError(url)

        with (
            patch("engage.identity.adapters.oidc.guarded_request", side_effect=fake_guarded),
            pytest.raises(OidcIdentityError, match="unsupported signing algorithm"),
        ):
            OidcIdentityAdapter(provider).exchange(
                "c", "v", "https://engage.example.edu/cb", expected_nonce="nonce-1"
            )


@pytest.mark.django_db
def test_oidc_adapter_unknown_kid_triggers_single_jwks_refetch() -> None:
    """Verify unknown kid bypasses cached JWKS once on rotation and does not loop."""
    provider = _oidc_provider(issuer="https://idp.example.edu")
    old_key, old_jwk = _rsa_jwk("old-kid")
    new_key, new_jwk = _rsa_jwk("new-kid")
    discovery = {
        "issuer": "https://idp.example.edu",
        "authorization_endpoint": "https://idp.example.edu/auth",
        "token_endpoint": "https://idp.example.edu/token",
        "jwks_uri": "https://idp.example.edu/jwks",
    }
    now = datetime.now(tz=UTC)

    def make_token(key: rsa.RSAPrivateKey, kid: str, nonce: str) -> str:
        return jwt.encode(
            {
                "iss": "https://idp.example.edu",
                "sub": "sub-1",
                "aud": "engage-oidc-client",
                "exp": int((now + timedelta(minutes=5)).timestamp()),
                "iat": int(now.timestamp()),
                "nonce": nonce,
            },
            key,
            algorithm="RS256",
            headers={"kid": kid},
        )

    jwks_fetches = 0
    current_jwks = {"keys": [old_jwk]}
    current_token = make_token(old_key, "old-kid", "n1")

    def fake_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        nonlocal jwks_fetches
        if url.endswith("openid-configuration"):
            return _json_response(discovery)
        if url.endswith("/token"):
            return _json_response({"id_token": current_token})
        if url.endswith("/jwks"):
            jwks_fetches += 1
            return _json_response(current_jwks)
        raise AssertionError(url)

    adapter = OidcIdentityAdapter(provider)
    with patch("engage.identity.adapters.oidc.guarded_request", side_effect=fake_guarded):
        # 1. Warm JWKS cache with old-kid
        adapter.exchange("c", "v", "https://engage.example.edu/cb", expected_nonce="n1")
        assert jwks_fetches == 1

        # 2. Rotate key on IdP; cached JWKS lacks new-kid -> single forced refetch
        current_jwks = {"keys": [new_jwk]}
        current_token = make_token(new_key, "new-kid", "n2")
        profile = adapter.exchange("c", "v", "https://engage.example.edu/cb", expected_nonce="n2")
        assert profile.external_user_id == "sub-1"
        assert jwks_fetches == 2

        # 3. Truly unknown kid triggers at most 1 refetch, then fails cleanly
        current_token = make_token(new_key, "nonexistent-kid", "n3")
        with pytest.raises(OidcIdentityError, match="No matching signing key"):
            adapter.exchange("c", "v", "https://engage.example.edu/cb", expected_nonce="n3")
        assert jwks_fetches == 3


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("claim_overrides", "expected_nonce", "expected_error"),
    [
        ({"nonce": "wrong-nonce"}, "expected-nonce", "nonce mismatch"),
        ({"nonce": None}, "expected-nonce", "nonce mismatch"),
        ({"aud": ["engage-oidc-client", "other-app"]}, "expected-nonce", "multi-audience azp"),
        (
            {"aud": ["engage-oidc-client", "other-app"], "azp": "other-app"},
            "expected-nonce",
            "multi-audience azp",
        ),
        ({"aud": "engage-oidc-client", "azp": "other-app"}, "expected-nonce", "azp claim"),
        ({"sub": "x" * 256}, "expected-nonce", "invalid or overlong sub"),
    ],
)
def test_oidc_adapter_rejects_invalid_claims(
    claim_overrides: dict[str, Any],
    expected_nonce: str,
    expected_error: str,
) -> None:
    """Verify nonce, multi/single-aud azp, and overlong sub checks."""
    provider = _oidc_provider(issuer="https://idp.example.edu")
    private_key, jwk = _rsa_jwk("k1")
    discovery = {
        "issuer": "https://idp.example.edu",
        "authorization_endpoint": "https://idp.example.edu/auth",
        "token_endpoint": "https://idp.example.edu/token",
        "jwks_uri": "https://idp.example.edu/jwks",
    }
    now = datetime.now(tz=UTC)
    claims: dict[str, Any] = {
        "iss": "https://idp.example.edu",
        "sub": "sub-ok",
        "aud": "engage-oidc-client",
        "exp": int((now + timedelta(minutes=5)).timestamp()),
        "iat": int(now.timestamp()),
        "nonce": expected_nonce,
    }
    for key, val in claim_overrides.items():
        if val is None:
            claims.pop(key, None)
        else:
            claims[key] = val

    token = jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": "k1"})

    def fake_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        if url.endswith("openid-configuration"):
            return _json_response(discovery)
        if url.endswith("/token"):
            return _json_response({"id_token": token})
        if url.endswith("/jwks"):
            return _json_response({"keys": [jwk]})
        raise AssertionError(url)

    with (
        patch("engage.identity.adapters.oidc.guarded_request", side_effect=fake_guarded),
        pytest.raises(OidcIdentityError, match=expected_error),
    ):
        OidcIdentityAdapter(provider).exchange(
            "c", "v", "https://engage.example.edu/cb", expected_nonce=expected_nonce
        )


@pytest.mark.django_db
def test_oidc_adapter_userinfo_sub_mismatch_and_email_verified_false() -> None:
    """Verify UserInfo sub mismatch raises OAuthExchangeError and unverified emails are ignored."""
    provider = _oidc_provider(issuer="https://idp.example.edu")
    private_key, jwk = _rsa_jwk("k1")
    discovery = {
        "issuer": "https://idp.example.edu",
        "authorization_endpoint": "https://idp.example.edu/auth",
        "token_endpoint": "https://idp.example.edu/token",
        "jwks_uri": "https://idp.example.edu/jwks",
        "userinfo_endpoint": "https://idp.example.edu/userinfo",
    }
    now = datetime.now(tz=UTC)
    id_token = jwt.encode(
        {
            "iss": "https://idp.example.edu",
            "sub": "real-sub",
            "aud": "engage-oidc-client",
            "exp": int((now + timedelta(minutes=5)).timestamp()),
            "iat": int(now.timestamp()),
            "nonce": "n1",
            "email": "unverified@example.edu",
            "email_verified": False,
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "k1"},
    )

    userinfo_payload = {"sub": "wrong-sub", "email": "real@example.edu", "name": "Other"}

    def fake_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        if url.endswith("openid-configuration"):
            return _json_response(discovery)
        if url.endswith("/token"):
            return _json_response({"access_token": "at-1", "id_token": id_token})
        if url.endswith("/jwks"):
            return _json_response({"keys": [jwk]})
        if url.endswith("/userinfo"):
            return _json_response(userinfo_payload)
        raise AssertionError(url)

    with patch("engage.identity.adapters.oidc.guarded_request", side_effect=fake_guarded):
        with pytest.raises(OAuthExchangeError, match="userinfo subject does not match"):
            OidcIdentityAdapter(provider).exchange(
                "c", "v", "https://engage.example.edu/cb", expected_nonce="n1"
            )

        # When userinfo sub matches and email_verified=False, unverified email is ignored
        userinfo_payload = {
            "sub": "real-sub",
            "email": "unverified@example.edu",
            "email_verified": False,
            "name": "Real Name",
        }
        profile = OidcIdentityAdapter(provider).exchange(
            "c", "v", "https://engage.example.edu/cb", expected_nonce="n1"
        )
        assert profile.email is None
        assert profile.name == "Real Name"


# -----------------------------------------------------------------------------
# 3. Shared Login Initiation & Completion Seams (Direct Login + LTI Continue)
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_direct_oidc_login_initiate_and_callback_flow(client: Client) -> None:
    """Verify login_initiate_view -> callback_view with OidcIdentityAdapter end-to-end."""
    provider = _oidc_provider(issuer="https://idp.example.edu")
    private_key, jwk = _rsa_jwk("k1")
    discovery = {
        "issuer": "https://idp.example.edu",
        "authorization_endpoint": "https://idp.example.edu/authorize",
        "token_endpoint": "https://idp.example.edu/token",
        "jwks_uri": "https://idp.example.edu/jwks",
    }

    def fake_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        if url.endswith("openid-configuration"):
            return _json_response(discovery)
        if url.endswith("/jwks"):
            return _json_response({"keys": [jwk]})
        if url.endswith("/token"):
            attempt = OAuthAttempt.objects.get(provider=provider)
            now = datetime.now(tz=UTC)
            id_token = jwt.encode(
                {
                    "iss": "https://idp.example.edu",
                    "sub": "oidc-sub-88",
                    "aud": "engage-oidc-client",
                    "exp": int((now + timedelta(minutes=5)).timestamp()),
                    "iat": int(now.timestamp()),
                    "nonce": attempt.nonce,
                    "email": "bad-email-without-at",
                    "email_verified": True,
                    "name": "Z" * 300,
                },
                private_key,
                algorithm="RS256",
                headers={"kid": "k1"},
            )
            return _json_response({"id_token": id_token})
        raise AssertionError(url)

    with patch("engage.identity.adapters.oidc.guarded_request", side_effect=fake_guarded):
        init_res = client.get(
            f"{reverse('identity:login', kwargs={'provider_id': provider.id})}?next=/events/"
        )
        assert init_res.status_code == 302
        assert init_res["X-Frame-Options"] == "DENY"
        qs = parse_qs(urlsplit(init_res["Location"]).query)
        state = qs["state"][0]
        nonce = qs["nonce"][0]

        attempt = OAuthAttempt.objects.get(provider=provider)
        assert attempt.nonce == nonce
        assert attempt.code_verifier

        cb_res = client.get(
            reverse("identity:callback", kwargs={"provider_id": provider.id}),
            {"code": "auth-code-1", "state": state},
        )

    assert cb_res.status_code == 302
    assert cb_res["Location"] == "/events/"
    user = User.objects.get(
        provider_accounts__provider=provider,
        provider_accounts__external_user_id="oidc-sub-88",
    )
    assert user.email is None  # invalid email cleanly dropped instead of crashing
    assert len(user.display_name) == 255  # capped cleanly


@pytest.mark.django_db
def test_saml_login_initiate_fails_gracefully(client: Client) -> None:
    """Verify unconfigured SAML providers fail gracefully with 503 in initiate_provider_login."""
    saml = LoginProvider.objects.create(kind="saml", name="Campus SAML", enabled=True)
    res = client.get(
        reverse("identity:login", kwargs={"provider_id": saml.id}),
        HTTP_ACCEPT="application/json",
    )
    assert res.status_code == 503
    assert res.json()["error"] == "provider_not_configured"


@pytest.mark.django_db
def test_lti_continue_and_callback_with_oidc_provider_distinct_subjects(
    client: Client,
) -> None:
    """Verify LTI continue_view -> OIDC callback completes even when OIDC sub != LTI sub."""
    provider = _oidc_provider(issuer="https://idp.example.edu")
    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-client-1",
        auth_login_url="https://lms.example.edu/login",
        auth_token_url="https://lms.example.edu/token",
        platform_jwks_url="https://lms.example.edu/jwks",
        login_provider=provider,
        enabled=True,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    ctx = LTIContext.objects.create(deployment=dep, context_id="course-1", title="Biology 101")
    raw_token = "pending-token-oidc-1"
    raw_corr = "corr-oidc-1"
    pending = PendingLaunch.objects.create(
        token_hash=_digest(raw_token),
        correlation_hash=_digest(raw_corr),
        registration=reg,
        deployment=dep,
        context=ctx,
        subject="lti-opaque-sub-999",
        resource_link_id="rl-1",
        engage_target="event:1234",
        recognized_roles=["Learner"],
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client.cookies[CORRELATION_COOKIE] = raw_corr

    private_key, jwk = _rsa_jwk("k1")
    discovery = {
        "issuer": "https://idp.example.edu",
        "authorization_endpoint": "https://idp.example.edu/authorize",
        "token_endpoint": "https://idp.example.edu/token",
        "jwks_uri": "https://idp.example.edu/jwks",
    }

    def fake_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        if url.endswith("openid-configuration"):
            return _json_response(discovery)
        if url.endswith("/jwks"):
            return _json_response({"keys": [jwk]})
        if url.endswith("/token"):
            attempt = OAuthAttempt.objects.get(provider=provider)
            now = datetime.now(tz=UTC)
            id_token = jwt.encode(
                {
                    "iss": "https://idp.example.edu",
                    "sub": "institutional-sso-alice",  # Intentionally differs from LTI subject!
                    "aud": "engage-oidc-client",
                    "exp": int((now + timedelta(minutes=5)).timestamp()),
                    "iat": int(now.timestamp()),
                    "nonce": attempt.nonce,
                    "email": "alice@example.edu",
                    "email_verified": True,
                    "name": "Alice SSO",
                },
                private_key,
                algorithm="RS256",
                headers={"kid": "k1"},
            )
            return _json_response({"id_token": id_token})
        raise AssertionError(url)

    with (
        patch("engage.identity.adapters.oidc.guarded_request", side_effect=fake_guarded),
        patch(
            "engage.identity.flows.resolve_post_launch_destination",
            return_value=f"/c/{ctx.id}/events/1234/",
        ) as mock_dest,
    ):
        cont_res = client.get(reverse("lti:continue", kwargs={"token": raw_token}))
        assert cont_res.status_code == 302
        assert cont_res["X-Frame-Options"] == "DENY"
        qs = parse_qs(urlsplit(cont_res["Location"]).query)
        state = qs["state"][0]

        # continue_view pre-marks PendingLaunch.consumed_at before external redirect
        pending.refresh_from_db()
        assert pending.is_consumed

        cb_res = client.get(
            reverse("identity:callback", kwargs={"provider_id": provider.id}),
            {"code": "code-lti-1", "state": state},
        )

        assert cb_res.status_code == 302
        assert cb_res["Location"] == reverse("identity:confirm_link")
        prompt_res = client.get(cb_res["Location"])
        assert prompt_res.status_code == 200
        assert b"Confirm account link" in prompt_res.content
        assert b"Continue and link account" in prompt_res.content
        assert not LTIIdentity.objects.filter(
            registration=reg, subject="lti-opaque-sub-999"
        ).exists()

        import re as _re

        token_match = _re.search(rb'name="token"\s+value="([^"]+)"', prompt_res.content)
        assert token_match is not None
        confirm_token = token_match.group(1).decode("ascii")

        confirm_res = client.post(
            reverse("identity:confirm_link"),
            {"token": confirm_token, "decision": "confirm"},
        )
        assert confirm_res.status_code == 302
        assert confirm_res["Location"] == f"/c/{ctx.id}/events/1234/"
        mock_dest.assert_called_once()

    user = User.objects.get(email="alice@example.edu")
    assert LTIIdentity.objects.filter(
        registration=reg, subject="lti-opaque-sub-999", user=user
    ).exists()
    assert LaunchGrant.objects.filter(
        user=user, registration=reg, context=ctx, revoked_at__isnull=True
    ).exists()


@pytest.mark.django_db
def test_callback_rejects_pending_launch_provider_mismatch_and_bad_profile(
    client: Client,
) -> None:
    """Verify callback refuses mismatched PendingLaunch provider and overlong external_user_id."""
    provider = _oidc_provider(issuer="https://idp.example.edu", client_id="c1")
    other_provider = _oidc_provider(issuer="https://other-idp.example.edu", client_id="c2")
    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-c1",
        login_provider=other_provider,
        enabled=True,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="1")
    pending = PendingLaunch.objects.create(
        token_hash="t" * 64,
        correlation_hash="c" * 64,
        registration=reg,
        deployment=dep,
        subject="sub-1",
        resource_link_id="rl-1",
        expires_at=timezone.now() + timedelta(minutes=5),
    )

    session = client.session
    session["_auth_init"] = "1"
    session.save()
    state = "state-mismatch"
    OAuthAttempt.objects.create(
        provider=provider,
        state_hash=hashlib.sha256(state.encode()).hexdigest(),
        code_verifier="v",
        nonce="n",
        session_binding=hashlib.sha256(session.session_key.encode()).hexdigest(),
        pending_launch=pending,
        expires_at=timezone.now() + timedelta(minutes=5),
    )

    res = client.get(
        reverse("identity:callback", kwargs={"provider_id": provider.id}),
        {"code": "code-1", "state": state},
        HTTP_ACCEPT="application/json",
    )
    assert res.status_code == 400
    assert res.json()["error"] == "state_invalid"

    # Also verify complete_provider_login rejects overlong external_user_id cleanly
    req = MagicMock()
    req.headers = {"Accept": "application/json"}
    err_res = complete_provider_login(
        req,
        provider,
        Profile(external_user_id="x" * 256, username="u", email=None, name="N"),
    )
    assert err_res.status_code == 400


# -----------------------------------------------------------------------------
# 4. LTI Provider Sites, Admin Confirmation, and engage_doctor OIDC Checks
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_approval_confirmation_and_transfer_with_oidc_provider(admin_client: Client) -> None:
    """Verify OIDC LoginProvider shows issuer and raises zero false host mismatch warnings."""
    oidc = _oidc_provider(issuer="https://sso.campus.edu/")
    old_reg = LTIRegistration.objects.create(
        issuer="https://lms.campus.edu",
        client_id="old-lti",
        auth_login_url="https://lms.campus.edu/login",
        auth_token_url="https://lms.campus.edu/token",
        platform_jwks_url="https://lms.campus.edu/jwks",
        login_provider=oidc,
        enabled=True,
    )
    pending_reg = LTIRegistration.objects.create(
        issuer="https://lms.campus.edu",
        client_id="new-lti",
        auth_login_url="https://lms.campus.edu/login",
        auth_token_url="https://lms.campus.edu/token",
        platform_jwks_url="https://lms.campus.edu/jwks",
        login_provider=oidc,
        enabled=False,
    )

    assert provider_matches_registration_for_transfer(oidc, pending_reg, old_reg)

    preview = admin_client.post(
        reverse("admin:lti_ltiregistration_changelist"),
        {
            "action": "approve_and_enable",
            "_selected_action": [str(pending_reg.pk)],
        },
    )
    assert preview.status_code == 200
    html = preview.content.decode()
    assert f"<code>{oidc.issuer}</code>" in html
    assert "<code></code>" not in html
    assert "login provider address does not match the issuer." not in html

    # Admin LoginProvider pages work with OIDC
    assert admin_client.get(reverse("admin:identity_loginprovider_changelist")).status_code == 200
    assert (
        admin_client.get(reverse("admin:identity_loginprovider_change", args=[oidc.pk])).status_code
        == 200
    )


@pytest.mark.django_db
@pytest.mark.usefixtures("doctor_ready")
def test_engage_doctor_oidc_and_saml_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify engage_doctor validates OIDC HTTPS, secrets, scopes, and handles SAML cleanly."""
    monkeypatch.setenv("OIDC_OK_SECRET", "valid-secret")
    _oidc_provider(
        issuer="https://sso.campus.edu",
        client_id="oidc-ok",
        client_secret_env="OIDC_OK_SECRET",
        scopes="openid profile email",
    )
    out = io.StringIO()
    call_command("engage_doctor", skip_network=True, no_color=True, stdout=out)
    assert "secret found in environment 'OIDC_OK_SECRET'" in out.getvalue()

    # Non-HTTPS issuer in production fails
    monkeypatch.setattr("django.conf.settings.DEBUG", False)
    monkeypatch.setattr(
        "django.conf.settings.SECRET_KEY", "a-secure-secret-key-for-doctor-testing-12345"
    )
    monkeypatch.setattr(
        "django.conf.settings.SECURE_PROXY_SSL_HEADER", ("HTTP_X_FORWARDED_PROTO", "https")
    )
    bad_oidc = _oidc_provider(
        issuer="http://sso-insecure.campus.edu",
        client_id="oidc-http",
        client_secret_env="",
        scopes="profile email",
    )
    out_fail = io.StringIO()
    with pytest.raises(CommandError):
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out_fail)
    text = out_fail.getvalue()
    assert "OIDC issuer must use https:// outside local development." in text
    assert "no client secret configured" in text
    assert "missing 'openid'" in text
    bad_oidc.delete()

    # Unconfigured SAML fails cleanly in engage_doctor
    LoginProvider.objects.create(kind="saml", name="Pending SAML")
    out_saml = io.StringIO()
    with pytest.raises(CommandError):
        call_command("engage_doctor", skip_network=True, no_color=True, stdout=out_saml)
    assert "missing SAMLProviderConfig." in out_saml.getvalue()


# -----------------------------------------------------------------------------
# 5. Security Hardening & Regression Tests
# -----------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad_next",
    [
        "/" + ("a" * 600),
        "/foo\x00bar",
        "/foo\nbar",
        "/foo\rbar",
        "/foo\x7fbar",
    ],
)
def test_login_initiate_sanitizes_overlong_and_control_char_next_path(
    client: Client, bad_next: str
) -> None:
    """Verify >512 char or control-character ?next= values fall back to '/' cleanly."""
    from engage.identity.flows import is_safe_same_origin_path

    assert not is_safe_same_origin_path(bad_next)
    provider = _oidc_provider(issuer="https://idp.example.edu")
    discovery = {
        "issuer": "https://idp.example.edu",
        "authorization_endpoint": "https://idp.example.edu/authorize",
        "token_endpoint": "https://idp.example.edu/token",
        "jwks_uri": "https://idp.example.edu/jwks",
    }
    with patch(
        "engage.identity.adapters.oidc.guarded_request",
        return_value=_json_response(discovery),
    ):
        res = client.get(
            reverse("identity:login", kwargs={"provider_id": provider.id}),
            {"next": bad_next},
        )
    assert res.status_code == 302
    attempt = OAuthAttempt.objects.get(provider=provider)
    assert attempt.next_path == "/"


@pytest.mark.django_db
def test_continue_view_refuses_disabled_provider_without_consuming_pending_launch(
    client: Client,
) -> None:
    """Disabled provider linked to LTIRegistration fails closed in continue_view."""
    from engage.identity.flows import initiate_provider_login

    provider = _oidc_provider(issuer="https://idp.example.edu")
    provider.enabled = False
    provider.save(update_fields=["enabled"])

    reg = LTIRegistration.objects.create(
        issuer="https://lms.example.edu",
        client_id="lti-disabled-prov",
        login_provider=provider,
        enabled=True,
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="1")
    raw_token = "pending-disabled-tok"
    raw_corr = "corr-disabled-tok"
    pending = PendingLaunch.objects.create(
        token_hash=_digest(raw_token),
        correlation_hash=_digest(raw_corr),
        registration=reg,
        deployment=dep,
        subject="sub-1",
        resource_link_id="rl-1",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client.cookies[CORRELATION_COOKIE] = raw_corr

    res = client.get(
        reverse("lti:continue", kwargs={"token": raw_token}),
        HTTP_ACCEPT="application/json",
    )
    assert res.status_code == 404
    assert res.json()["error"] == "provider_disabled"
    pending.refresh_from_db()
    assert not pending.is_consumed
    assert not OAuthAttempt.objects.filter(provider=provider).exists()

    # Direct call to initiate_provider_login also fails closed for disabled provider
    req = MagicMock()
    req.headers = {"Accept": "application/json"}
    direct_res = initiate_provider_login(req, provider, pending_launch=pending)
    assert direct_res.status_code == 404


@pytest.mark.django_db
def test_oidc_adapter_fails_closed_when_configured_secret_missing_at_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Configured client_secret_env resolving empty raises OAuthExchangeError."""
    monkeypatch.delenv("MISSING_OIDC_SECRET", raising=False)
    provider = _oidc_provider(
        issuer="https://idp.example.edu",
        client_secret_env="MISSING_OIDC_SECRET",
    )
    with pytest.raises(OAuthExchangeError, match="could not be resolved"):
        OidcIdentityAdapter(provider).exchange(
            "code-1",
            "verifier-1",
            "https://engage.example.edu/auth/callback/1/",
            expected_nonce="nonce-1",
        )


@pytest.mark.django_db
def test_complete_provider_login_strips_control_chars_from_username_and_name() -> None:
    """Verify _sanitize_profile strips ASCII control characters before persisting."""
    provider = LoginProvider.objects.create(
        kind="openedx",
        name="Open edX",
        base_url="https://lms.example.edu",
        client_id="edx-c",
        client_secret_env="EDX_SEC",
    )
    req = MagicMock()
    req.headers = {"Accept": "application/json"}
    req.session = MagicMock()

    with patch("engage.identity.flows.auth_login"):
        res = complete_provider_login(
            req,
            provider,
            Profile(
                external_user_id="edx-user-ctrl",
                username="bad\x00user\nname\x7f",
                email="ctrl@example.edu",
                name="Alice\x00\r\nSmith\x7f",
            ),
        )
    assert res.status_code == 302
    user = User.objects.get(email="ctrl@example.edu")
    assert user.display_name == "AliceSmith"
    assert user.provider_accounts.get().username == "badusername"


def test_login_provider_site_summary_precedence() -> None:
    """Verify site_summary returns issuer for oidc and base_url for LMS kinds."""
    oidc_with_base = LoginProvider(
        kind="oidc",
        name="OIDC",
        base_url="https://stale-base.example.edu",
        issuer="https://idp.example.edu/",
        client_id="c1",
    )
    assert oidc_with_base.site_summary == "https://idp.example.edu/"

    lms_with_issuer = LoginProvider(
        kind="moodle",
        name="Moodle",
        base_url="https://moodle.example.edu",
        issuer="https://other.example.edu",
        client_id="c2",
    )
    assert lms_with_issuer.site_summary == "https://moodle.example.edu"
