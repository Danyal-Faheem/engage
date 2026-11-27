"""Tests for B8: native PyJWT inbound LTI 1.3 validator and mode dispatch."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Any

import jwt
import pytest
import requests
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, RequestFactory
from django.utils import timezone
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from engage.lti.models import LTIDeployment, LTIRegistration, OIDCLoginAttempt
from engage.lti.services import (
    CORRELATION_COOKIE,
    DEEP_LINKING_REQUEST_MESSAGE,
    DEEP_LINKING_SETTINGS_CLAIM,
    LTI_CONTEXT_CLAIM,
    LTI_DEPLOYMENT_CLAIM,
    LTI_MESSAGE_TYPE_CLAIM,
    LTI_RESOURCE_LINK_CLAIM,
    LTI_ROLES_CLAIM,
    LTI_TARGET_CLAIM,
    LTI_VERSION_CLAIM,
    RESOURCE_LAUNCH_MESSAGE,
    ROLE_PREFIX,
    LTIValidationError,
    ReplayError,
    _digest,
    validate_signed_launch,
)
from engage.lti.validator import validate_signed_launch as pyjwt_validate_signed_launch


def _rsa_key_and_jwk(kid: str = "rsa-1") -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = kid
    jwk_dict["use"] = "sig"
    return private_key, jwk_dict


def _ec_key_and_jwk(kid: str = "ec-1") -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk_dict = json.loads(ECAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = kid
    jwk_dict["use"] = "sig"
    return private_key, jwk_dict


def _fake_jwks_session(keys_provider: Any) -> Any:
    """Build a fake requests.Session returning keys from ``keys_provider()``."""

    class _FakeSession:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, url: str, **kwargs: Any) -> requests.Response:
            self.calls += 1
            resp = requests.Response()
            resp.status_code = 200
            resp._content = json.dumps({"keys": keys_provider()}).encode("utf-8")
            resp._content_consumed = True
            resp.url = url
            return resp

    return _FakeSession()


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


@pytest.fixture
def reg_and_dep(db: Any) -> tuple[LTIRegistration, LTIDeployment]:
    reg = LTIRegistration.objects.create(
        issuer="https://platform.example.edu",
        client_id="engage-client-1",
        auth_login_url="https://platform.example.edu/oidc/auth",
        auth_token_url="https://platform.example.edu/oauth/token",
        platform_jwks_url="https://platform.example.edu/.well-known/jwks.json",
    )
    dep = LTIDeployment.objects.create(registration=reg, deployment_id="dep-1")
    return reg, dep


def _make_attempt(
    reg: LTIRegistration,
    *,
    state: str = "state-1",
    nonce: str = "nonce-1",
    binding: str = "binding-1",
    consumed: bool = False,
    expired: bool = False,
) -> OIDCLoginAttempt:
    now = timezone.now()
    return OIDCLoginAttempt.objects.create(
        registration=reg,
        state_hash=_digest(state),
        nonce_hash=_digest(nonce),
        browser_binding_hash=_digest(binding),
        expected_target="http://testserver/lti/launch/",
        expires_at=now - timedelta(minutes=1) if expired else now + timedelta(minutes=5),
        consumed_at=now if consumed else None,
    )


def _base_claims(
    reg: LTIRegistration,
    dep: LTIDeployment,
    *,
    nonce: str = "nonce-1",
    now_ts: float | None = None,
) -> dict[str, Any]:
    ts = now_ts if now_ts is not None else timezone.now().timestamp()
    return {
        "iss": reg.issuer,
        "aud": reg.client_id,
        "sub": "user-123",
        "nonce": nonce,
        "iat": int(ts) - 5,
        "exp": int(ts) + 300,
        LTI_VERSION_CLAIM: "1.3.0",
        LTI_MESSAGE_TYPE_CLAIM: RESOURCE_LAUNCH_MESSAGE,
        LTI_DEPLOYMENT_CLAIM: dep.deployment_id,
        LTI_RESOURCE_LINK_CLAIM: {"id": "rl-1"},
        LTI_TARGET_CLAIM: "http://testserver/lti/launch/",
        LTI_ROLES_CLAIM: [f"{ROLE_PREFIX}Learner"],
        LTI_CONTEXT_CLAIM: {"id": "ctx-1", "title": "Course 1"},
    }


def _launch_request(
    *,
    id_token: str,
    state: str = "state-1",
    binding: str | None = "binding-1",
) -> Any:
    rf = RequestFactory()
    req = rf.post("/lti/launch/", {"state": state, "id_token": id_token})
    if binding is not None:
        req.COOKIES[CORRELATION_COOKIE] = binding
    return req


@pytest.mark.django_db
def test_pyjwt_validator_accepts_valid_rsa_and_ec_launches(
    monkeypatch: pytest.MonkeyPatch,
    reg_and_dep: tuple[LTIRegistration, LTIDeployment],
) -> None:
    reg, dep = reg_and_dep
    rsa_priv, rsa_jwk = _rsa_key_and_jwk("rsa-1")
    ec_priv, ec_jwk = _ec_key_and_jwk("ec-1")
    session = _fake_jwks_session(lambda: [rsa_jwk, ec_jwk])
    monkeypatch.setattr("engage.lti.services._jwks_session", lambda r: session)

    _make_attempt(reg, state="s-rsa", nonce="n-rsa", binding="b-rsa")
    rsa_token = jwt.encode(
        _base_claims(reg, dep, nonce="n-rsa"),
        rsa_priv,
        algorithm="RS256",
        headers={"kid": "rsa-1"},
    )
    rsa_claims = pyjwt_validate_signed_launch(
        _launch_request(id_token=rsa_token, state="s-rsa", binding="b-rsa"),
        reg,
    )
    assert rsa_claims["sub"] == "user-123"

    _make_attempt(reg, state="s-ec", nonce="n-ec", binding="b-ec")
    ec_token = jwt.encode(
        _base_claims(reg, dep, nonce="n-ec"),
        ec_priv,
        algorithm="ES256",
        headers={"kid": "ec-1"},
    )
    ec_claims = pyjwt_validate_signed_launch(
        _launch_request(id_token=ec_token, state="s-ec", binding="b-ec"),
        reg,
    )
    assert ec_claims["sub"] == "user-123"
    assert session.calls == 1


@pytest.mark.django_db
def test_pyjwt_validator_rejects_negative_security_vectors(
    monkeypatch: pytest.MonkeyPatch,
    reg_and_dep: tuple[LTIRegistration, LTIDeployment],
) -> None:
    reg, dep = reg_and_dep
    rsa_priv, rsa_jwk = _rsa_key_and_jwk("rsa-1")
    _ec_priv, ec_jwk = _ec_key_and_jwk("ec-1")
    keys = [rsa_jwk, ec_jwk]
    session = _fake_jwks_session(lambda: keys)
    monkeypatch.setattr("engage.lti.services._jwks_session", lambda r: session)

    def _run_token(
        token: str,
        *,
        state: str = "state-1",
        binding: str | None = "binding-1",
    ) -> dict[str, Any]:
        return pyjwt_validate_signed_launch(
            _launch_request(id_token=token, state=state, binding=binding),
            reg,
        )

    _make_attempt(reg)
    base = _base_claims(reg, dep)

    # 1. Malformed token & alg=none & HS256 key confusion
    with pytest.raises(LTIValidationError):
        _run_token("not-a-jwt")
    none_token = jwt.encode(base, key="", algorithm="none", headers={"kid": "rsa-1"})
    with pytest.raises(LTIValidationError):
        _run_token(none_token)
    hs_token = jwt.encode(base, key="secret", algorithm="HS256", headers={"kid": "rsa-1"})
    with pytest.raises(LTIValidationError):
        _run_token(hs_token)

    # 2. Missing kid on multi-key JWKS rejected; kty/alg mismatch rejected
    no_kid_token = jwt.encode(base, rsa_priv, algorithm="RS256")
    with pytest.raises(LTIValidationError):
        _run_token(no_kid_token)
    wrong_kty_kid = jwt.encode(base, rsa_priv, algorithm="RS256", headers={"kid": "ec-1"})
    with pytest.raises(LTIValidationError):
        _run_token(wrong_kty_kid)

    # 3. Wrong/missing iss
    with pytest.raises(LTIValidationError):
        _run_token(
            jwt.encode(
                {**base, "iss": "https://evil.example.edu"},
                rsa_priv,
                algorithm="RS256",
                headers={"kid": "rsa-1"},
            )
        )
    no_iss = {k: v for k, v in base.items() if k != "iss"}
    with pytest.raises(LTIValidationError):
        _run_token(jwt.encode(no_iss, rsa_priv, algorithm="RS256", headers={"kid": "rsa-1"}))

    # 4. Wrong aud, multi-aud missing/wrong azp
    with pytest.raises(LTIValidationError):
        _run_token(
            jwt.encode(
                {**base, "aud": "other-client"},
                rsa_priv,
                algorithm="RS256",
                headers={"kid": "rsa-1"},
            )
        )
    with pytest.raises(LTIValidationError):
        _run_token(
            jwt.encode(
                {**base, "aud": [reg.client_id, "second-aud"]},
                rsa_priv,
                algorithm="RS256",
                headers={"kid": "rsa-1"},
            )
        )
    with pytest.raises(LTIValidationError):
        _run_token(
            jwt.encode(
                {**base, "aud": [reg.client_id, "second-aud"], "azp": "second-aud"},
                rsa_priv,
                algorithm="RS256",
                headers={"kid": "rsa-1"},
            )
        )
    # Multi-aud with matching azp succeeds
    multi_ok = jwt.encode(
        {**base, "aud": [reg.client_id, "second-aud"], "azp": reg.client_id},
        rsa_priv,
        algorithm="RS256",
        headers={"kid": "rsa-1"},
    )
    assert _run_token(multi_ok)["azp"] == reg.client_id

    # 5. Expired exp, future iat, exp <= iat
    now_ts = timezone.now().timestamp()
    with pytest.raises(LTIValidationError):
        _run_token(
            jwt.encode(
                {**base, "exp": int(now_ts) - 120},
                rsa_priv,
                algorithm="RS256",
                headers={"kid": "rsa-1"},
            )
        )
    with pytest.raises(LTIValidationError):
        _run_token(
            jwt.encode(
                {**base, "iat": int(now_ts) + 120, "exp": int(now_ts) + 600},
                rsa_priv,
                algorithm="RS256",
                headers={"kid": "rsa-1"},
            )
        )
    with pytest.raises(LTIValidationError):
        _run_token(
            jwt.encode(
                {**base, "iat": int(now_ts) + 30, "exp": int(now_ts) + 10},
                rsa_priv,
                algorithm="RS256",
                headers={"kid": "rsa-1"},
            )
        )

    # 6. Wrong nonce, missing cookie, consumed attempt (ReplayError)
    with pytest.raises(LTIValidationError):
        _run_token(
            jwt.encode(
                {**base, "nonce": "wrong-nonce"},
                rsa_priv,
                algorithm="RS256",
                headers={"kid": "rsa-1"},
            )
        )
    valid_token = jwt.encode(base, rsa_priv, algorithm="RS256", headers={"kid": "rsa-1"})
    with pytest.raises(LTIValidationError):
        _run_token(valid_token, binding=None)

    _make_attempt(reg, state="state-replayed", nonce="nonce-r", binding="b-r", consumed=True)
    replayed_token = jwt.encode(
        _base_claims(reg, dep, nonce="nonce-r"),
        rsa_priv,
        algorithm="RS256",
        headers={"kid": "rsa-1"},
    )
    with pytest.raises(ReplayError):
        _run_token(replayed_token, state="state-replayed", binding="b-r")

    # 7. Unknown deployment_id, wrong version, unsupported message_type, missing sub
    with pytest.raises(LTIValidationError):
        _run_token(
            jwt.encode(
                {**base, LTI_DEPLOYMENT_CLAIM: "unknown-dep"},
                rsa_priv,
                algorithm="RS256",
                headers={"kid": "rsa-1"},
            )
        )
    with pytest.raises(LTIValidationError):
        _run_token(
            jwt.encode(
                {**base, LTI_VERSION_CLAIM: "1.2.0"},
                rsa_priv,
                algorithm="RS256",
                headers={"kid": "rsa-1"},
            )
        )
    with pytest.raises(LTIValidationError):
        _run_token(
            jwt.encode(
                {**base, LTI_MESSAGE_TYPE_CLAIM: "LtiSubmissionReviewRequest"},
                rsa_priv,
                algorithm="RS256",
                headers={"kid": "rsa-1"},
            )
        )
    with pytest.raises(LTIValidationError):
        _run_token(
            jwt.encode(
                {**base, "sub": ""},
                rsa_priv,
                algorithm="RS256",
                headers={"kid": "rsa-1"},
            )
        )

    # 8. Missing resource_link.id or missing deep_linking_settings
    with pytest.raises(LTIValidationError):
        _run_token(
            jwt.encode(
                {**base, LTI_RESOURCE_LINK_CLAIM: {}},
                rsa_priv,
                algorithm="RS256",
                headers={"kid": "rsa-1"},
            )
        )
    dl_bad = {
        **base,
        LTI_MESSAGE_TYPE_CLAIM: DEEP_LINKING_REQUEST_MESSAGE,
    }
    dl_bad.pop(LTI_RESOURCE_LINK_CLAIM, None)
    with pytest.raises(LTIValidationError):
        _run_token(jwt.encode(dl_bad, rsa_priv, algorithm="RS256", headers={"kid": "rsa-1"}))

    dl_good = {
        **dl_bad,
        DEEP_LINKING_SETTINGS_CLAIM: {
            "deep_link_return_url": "https://platform.example.edu/dl",
            "accept_types": ["ltiResourceLink"],
            "accept_presentation_document_targets": ["window"],
        },
    }
    assert (
        _run_token(jwt.encode(dl_good, rsa_priv, algorithm="RS256", headers={"kid": "rsa-1"}))[
            LTI_MESSAGE_TYPE_CLAIM
        ]
        == DEEP_LINKING_REQUEST_MESSAGE
    )


@pytest.mark.django_db
def test_pyjwt_validator_unknown_kid_refetch_cooldown_and_single_key_no_kid(
    monkeypatch: pytest.MonkeyPatch,
    reg_and_dep: tuple[LTIRegistration, LTIDeployment],
) -> None:
    reg, dep = reg_and_dep
    rsa_priv, rsa_jwk = _rsa_key_and_jwk("rsa-1")
    current_keys = [rsa_jwk]
    session = _fake_jwks_session(lambda: current_keys)
    monkeypatch.setattr("engage.lti.services._jwks_session", lambda r: session)

    _make_attempt(reg)
    # Single-key JWKS allows missing kid
    no_kid_token = jwt.encode(_base_claims(reg, dep), rsa_priv, algorithm="RS256")
    claims = pyjwt_validate_signed_launch(_launch_request(id_token=no_kid_token), reg)
    assert claims["sub"] == "user-123"
    assert session.calls == 1

    # First unknown kid triggers one refetch (sets cooldown); further unknown kids skip refetch.
    for unknown_kid in ("unknown-1", "unknown-2", "unknown-3"):
        bad_tok = jwt.encode(
            _base_claims(reg, dep),
            rsa_priv,
            algorithm="RS256",
            headers={"kid": unknown_kid},
        )
        with pytest.raises(LTIValidationError):
            pyjwt_validate_signed_launch(_launch_request(id_token=bad_tok), reg)

    assert session.calls == 2


@pytest.mark.django_db
def test_lti_validator_modes_pyjwt_dual_and_pylti1p3(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
    caplog: pytest.LogCaptureFixture,
    reg_and_dep: tuple[LTIRegistration, LTIDeployment],
) -> None:
    reg, dep = reg_and_dep
    rsa_priv, rsa_jwk = _rsa_key_and_jwk("rsa-1")
    session = _fake_jwks_session(lambda: [rsa_jwk])
    monkeypatch.setattr("engage.lti.services._jwks_session", lambda r: session)

    # 1. pyjwt mode succeeds end-to-end through /lti/launch/ without calling pylti1p3
    settings.ENGAGE_LTI_VALIDATOR = "pyjwt"
    _make_attempt(reg, state="s-pyjwt", nonce="n-pyjwt", binding="b-pyjwt")
    token = jwt.encode(
        _base_claims(reg, dep, nonce="n-pyjwt"),
        rsa_priv,
        algorithm="RS256",
        headers={"kid": "rsa-1"},
    )
    monkeypatch.setattr(
        "engage.lti.services._validate_signed_launch_pylti1p3",
        lambda req, r: (_ for _ in ()).throw(AssertionError("pylti1p3 should not run")),
    )
    client.cookies[CORRELATION_COOKIE] = "b-pyjwt"
    res = client.post("/lti/launch/", {"state": "s-pyjwt", "id_token": token})
    assert res.status_code == 303

    # 2. dual mode runs PyJWT + shadow PyLTI1p3, logs discrepancy without leaking tokens
    settings.ENGAGE_LTI_VALIDATOR = "dual"
    _make_attempt(reg, state="s-dual", nonce="n-dual", binding="b-dual")
    dual_token = jwt.encode(
        _base_claims(reg, dep, nonce="n-dual"),
        rsa_priv,
        algorithm="RS256",
        headers={"kid": "rsa-1"},
    )
    monkeypatch.setattr(
        "engage.lti.services._validate_signed_launch_pylti1p3",
        lambda req, r: (_ for _ in ()).throw(LTIValidationError("legacy disagreed")),
    )
    with caplog.at_level(logging.WARNING, logger="engage.lti.services"):
        claims = validate_signed_launch(
            _launch_request(id_token=dual_token, state="s-dual", binding="b-dual"),
            reg,
        )
    assert claims["sub"] == "user-123"
    assert any("Dual LTI validator discrepancy" in rec.message for rec in caplog.records)
    assert all(dual_token not in rec.message for rec in caplog.records)

    # 3. pylti1p3 mode delegates to legacy path
    settings.ENGAGE_LTI_VALIDATOR = "pylti1p3"
    monkeypatch.setattr(
        "engage.lti.services._validate_signed_launch_pylti1p3",
        lambda req, r: {"sub": "from-pylti"},
    )
    assert validate_signed_launch(_launch_request(id_token=dual_token), reg) == {
        "sub": "from-pylti"
    }

    # 4. Invalid ENGAGE_LTI_VALIDATOR fails fast on settings validation logic
    with pytest.raises(ImproperlyConfigured):
        import importlib

        import engage.project.settings as settings_mod

        monkeypatch.setenv("ENGAGE_LTI_VALIDATOR", "invalid-mode")
        importlib.reload(settings_mod)
    monkeypatch.delenv("ENGAGE_LTI_VALIDATOR", raising=False)
    importlib.reload(settings_mod)


@pytest.mark.django_db
def test_pyjwt_validator_jwks_streaming_3xx_empty_error_cooldown_and_alg_miss(
    monkeypatch: pytest.MonkeyPatch,
    reg_and_dep: tuple[LTIRegistration, LTIDeployment],
) -> None:
    """JWKS fetcher rejects 3xx/oversized streams and applies empty/error/alg-scoped cooldowns."""
    from engage.lti.services import JWKS_MAX_BYTES

    reg, dep = reg_and_dep
    rsa_priv, rsa_jwk = _rsa_key_and_jwk("rsa-1")
    token_rs256 = jwt.encode(
        _base_claims(reg, dep),
        rsa_priv,
        algorithm="RS256",
        headers={"kid": "rsa-1"},
    )

    # 1. 3xx redirect response is rejected cleanly
    class _RedirectSession:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, url: str, **kwargs: Any) -> requests.Response:
            self.calls += 1
            resp = requests.Response()
            resp.status_code = 302
            resp.url = url
            resp._content = b"{}"
            resp._content_consumed = True
            return resp

    redirect_session = _RedirectSession()
    monkeypatch.setattr("engage.lti.services._jwks_session", lambda r: redirect_session)
    _make_attempt(reg)
    with pytest.raises(LTIValidationError, match="status 302"):
        pyjwt_validate_signed_launch(_launch_request(id_token=token_rs256), reg)
    assert redirect_session.calls == 1

    # 2. Fetch-failure cooldown stops repeated outbound JWKS storms on failing platform endpoints
    with pytest.raises(LTIValidationError, match="temporarily unavailable"):
        pyjwt_validate_signed_launch(_launch_request(id_token=token_rs256), reg)
    assert redirect_session.calls == 1

    # 3. Streaming oversized body without Content-Length aborts at JWKS_MAX_BYTES
    cache.clear()

    class _OversizedStreamResponse:
        status_code = 200
        headers: dict[str, str] = {}

        def __enter__(self) -> _OversizedStreamResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def iter_content(self, chunk_size: int = 8192) -> Any:
            yield b"x" * (JWKS_MAX_BYTES // 2)
            yield b"x" * (JWKS_MAX_BYTES // 2 + 128)
            raise AssertionError("Should not continue streaming past JWKS_MAX_BYTES")

    class _OversizedSession:
        def get(self, url: str, **kwargs: Any) -> _OversizedStreamResponse:
            assert kwargs.get("stream") is True
            assert kwargs.get("allow_redirects") is False
            return _OversizedStreamResponse()

    monkeypatch.setattr("engage.lti.services._jwks_session", lambda r: _OversizedSession())
    with pytest.raises(LTIValidationError, match="maximum size"):
        pyjwt_validate_signed_launch(_launch_request(id_token=token_rs256), reg)

    # 4. Empty {"keys": []} JWKS response is cached and throttled against repeated fetches
    cache.clear()
    empty_session = _fake_jwks_session(lambda: [])
    monkeypatch.setattr("engage.lti.services._jwks_session", lambda r: empty_session)
    with pytest.raises(LTIValidationError):
        pyjwt_validate_signed_launch(_launch_request(id_token=token_rs256), reg)
    with pytest.raises(LTIValidationError):
        pyjwt_validate_signed_launch(_launch_request(id_token=token_rs256), reg)
    assert empty_session.calls == 1

    # Different unknown kid triggers at most one cooldown-gated refetch
    other_kid_tok = jwt.encode(
        _base_claims(reg, dep),
        rsa_priv,
        algorithm="RS256",
        headers={"kid": "other-kid"},
    )
    with pytest.raises(LTIValidationError):
        pyjwt_validate_signed_launch(_launch_request(id_token=other_kid_tok), reg)
    with pytest.raises(LTIValidationError):
        pyjwt_validate_signed_launch(
            _launch_request(
                id_token=jwt.encode(
                    _base_claims(reg, dep),
                    rsa_priv,
                    algorithm="RS256",
                    headers={"kid": "third-kid"},
                )
            ),
            reg,
        )
    assert empty_session.calls == 2

    # 5. alg-scoped miss_key: ES256 with RSA kid does not poison RS256 with the same kid
    cache.clear()
    ec_priv, _ec_jwk = _ec_key_and_jwk("ec-1")
    mixed_session = _fake_jwks_session(lambda: [rsa_jwk])
    monkeypatch.setattr("engage.lti.services._jwks_session", lambda r: mixed_session)
    mismatched_alg_tok = jwt.encode(
        _base_claims(reg, dep),
        ec_priv,
        algorithm="ES256",
        headers={"kid": "rsa-1"},
    )
    with pytest.raises(LTIValidationError):
        pyjwt_validate_signed_launch(_launch_request(id_token=mismatched_alg_tok), reg)
    claims = pyjwt_validate_signed_launch(_launch_request(id_token=token_rs256), reg)
    assert claims["sub"] == "user-123"


@pytest.mark.django_db
def test_pyjwt_validator_deterministic_now_and_exp_leeway_alignment(
    monkeypatch: pytest.MonkeyPatch,
    reg_and_dep: tuple[LTIRegistration, LTIDeployment],
) -> None:
    """``now=`` controls exp/iat/nbf deterministically and matches validate_launch_claims leeway."""
    from engage.lti.services import validate_launch_claims

    reg, dep = reg_and_dep
    rsa_priv, rsa_jwk = _rsa_key_and_jwk("rsa-1")
    session = _fake_jwks_session(lambda: [rsa_jwk])
    monkeypatch.setattr("engage.lti.services._jwks_session", lambda r: session)

    fixed_now = timezone.now() + timedelta(days=30)
    fixed_ts = fixed_now.timestamp()
    attempt = OIDCLoginAttempt.objects.create(
        registration=reg,
        state_hash=_digest("state-now"),
        nonce_hash=_digest("nonce-now"),
        browser_binding_hash=_digest("binding-now"),
        expected_target="http://testserver/lti/launch/",
        expires_at=fixed_now + timedelta(minutes=5),
    )

    # Valid when evaluated against fixed_now (even though 30 days ahead of wall clock)
    good_claims = _base_claims(reg, dep, nonce="nonce-now", now_ts=fixed_ts)
    good_tok = jwt.encode(good_claims, rsa_priv, algorithm="RS256", headers={"kid": "rsa-1"})
    verified = pyjwt_validate_signed_launch(
        _launch_request(id_token=good_tok, state="state-now", binding="binding-now"),
        reg,
        now=fixed_now,
    )
    assert verified["sub"] == "user-123"

    # exp = now - 30s is rejected by both validator and validate_launch_claims
    expired_claims = {
        **good_claims,
        "iat": int(fixed_ts) - 120,
        "exp": int(fixed_ts) - 30,
    }
    expired_tok = jwt.encode(expired_claims, rsa_priv, algorithm="RS256", headers={"kid": "rsa-1"})
    with pytest.raises(LTIValidationError, match="expired"):
        pyjwt_validate_signed_launch(
            _launch_request(id_token=expired_tok, state="state-now", binding="binding-now"),
            reg,
            now=fixed_now,
        )
    with pytest.raises(LTIValidationError):
        validate_launch_claims(expired_claims, reg, attempt, now=fixed_now)

    # nbf = now + 30s is within 60s skew leeway; nbf = now + 120s is rejected
    nbf_ok_claims = {**good_claims, "nbf": int(fixed_ts) + 30}
    nbf_ok_tok = jwt.encode(nbf_ok_claims, rsa_priv, algorithm="RS256", headers={"kid": "rsa-1"})
    assert (
        pyjwt_validate_signed_launch(
            _launch_request(id_token=nbf_ok_tok, state="state-now", binding="binding-now"),
            reg,
            now=fixed_now,
        )["sub"]
        == "user-123"
    )
    nbf_far_claims = {**good_claims, "nbf": int(fixed_ts) + 120}
    nbf_far_tok = jwt.encode(nbf_far_claims, rsa_priv, algorithm="RS256", headers={"kid": "rsa-1"})
    with pytest.raises(LTIValidationError, match="not yet valid"):
        pyjwt_validate_signed_launch(
            _launch_request(id_token=nbf_far_tok, state="state-now", binding="binding-now"),
            reg,
            now=fixed_now,
        )
