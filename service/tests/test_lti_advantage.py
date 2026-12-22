"""Tests for LTI Advantage OAuth 2.0 client assertions, origin rules, token cache, and HTTP."""

from __future__ import annotations

import gzip
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any
from unittest import mock
from urllib.parse import parse_qs

import jwt
import pytest
import requests
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from django.core.cache import cache
from django.core.exceptions import ValidationError
from jwt.algorithms import RSAAlgorithm
from urllib3.exceptions import (
    ConnectTimeoutError,
    NewConnectionError,
    ProtocolError,
    ReadTimeoutError,
)

from engage import http_guard
from engage.http_guard import GuardedResponse, GuardError
from engage.identity.models import LoginProvider
from engage.lti.advantage import (
    AdvantageResponse,
    LTIAdvantageError,
    LTIAdvantageTokenError,
    _send_manual_request,
    advantage_request,
    build_client_assertion,
    fetch_service_token,
    is_allowed_service_url,
)
from engage.lti.ags import _handle_advantage_exception
from engage.lti.models import LTIRegistration
from engage.lti.tool_keys import rotate_tool_key
from engage.secret_store import generate_key
from local_server import RecordedRequest, StubResponse

NRPS_SCOPE = "https://purl.imsglobal.org/spec/lti-nrps/scope/contextmembership.readonly"
AGS_LINEITEM_SCOPE = "https://purl.imsglobal.org/spec/lti-ags/scope/lineitem"
AGS_READONLY_SCOPE = "https://purl.imsglobal.org/spec/lti-ags/scope/lineitem.readonly"


@pytest.fixture(autouse=True)
def clear_django_cache() -> None:
    """Keep token cache isolated per test."""
    cache.clear()


def _make_registration(
    *,
    issuer: str = "https://lms.example.edu",
    client_id: str = "engage-client-1",
    auth_login_url: str = "https://lms.example.edu/mod/lti/auth.php",
    auth_token_url: str = "https://lms.example.edu/mod/lti/token.php",
    platform_jwks_url: str = "https://lms.example.edu/mod/lti/certs.php",
    trusted_internal_jwks_url: str = "",
    source: str = LTIRegistration.Source.MANUAL,
    enabled: bool = True,
    login_provider: LoginProvider | None = None,
    allowed_service_origins: list[str] | None = None,
) -> LTIRegistration:
    return LTIRegistration.objects.create(
        issuer=issuer,
        client_id=client_id,
        auth_login_url=auth_login_url,
        auth_token_url=auth_token_url,
        platform_jwks_url=platform_jwks_url,
        trusted_internal_jwks_url=trusted_internal_jwks_url,
        source=source,
        enabled=enabled,
        login_provider=login_provider,
        allowed_service_origins=allowed_service_origins or [],
    )


# ---------------------------------------------------------------------------------------------
# Client assertions
# ---------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_build_client_assertion_signs_valid_rs256_jwt_without_nbf() -> None:
    """Client assertion carries required claims, omits nbf, and verifies with ToolKey's JWK."""
    tool_key = rotate_tool_key()
    assert tool_key is not None
    reg = _make_registration(auth_token_url="https://auth.example.edu/oauth2/token?tenant=1")

    token = build_client_assertion(reg)
    header = jwt.get_unverified_header(token)
    assert header == {"kid": tool_key.kid, "alg": "RS256", "typ": "JWT"}

    public_key = RSAAlgorithm.from_jwk(json.dumps(tool_key.public_jwk))
    assert isinstance(public_key, RSAPublicKey)
    claims = jwt.decode(
        token,
        public_key,
        algorithms=["RS256"],
        audience=reg.auth_token_url,
        issuer=reg.client_id,
    )
    assert claims["iss"] == reg.client_id
    assert claims["sub"] == reg.client_id
    assert claims["aud"] == reg.auth_token_url
    assert isinstance(claims["iat"], int)
    assert claims["exp"] == claims["iat"] + 300
    assert isinstance(claims["jti"], str) and len(claims["jti"]) >= 16
    assert "nbf" not in claims


@pytest.mark.django_db
def test_build_client_assertion_errors_when_key_or_token_url_missing() -> None:
    """Missing ToolKey or blank auth_token_url raises LTIAdvantageTokenError without secrets."""
    reg = _make_registration()
    with pytest.raises(LTIAdvantageTokenError) as no_key_err:
        build_client_assertion(reg)
    assert no_key_err.value.code == "no_active_tool_key"

    rotate_tool_key()
    reg_no_url = _make_registration(client_id="c2", auth_token_url="")
    with pytest.raises(LTIAdvantageTokenError) as no_url_err:
        build_client_assertion(reg_no_url)
    assert no_url_err.value.code == "missing_token_url"

    reg_no_client = _make_registration(client_id="", auth_token_url="https://lms.example.edu/t")
    with pytest.raises(LTIAdvantageTokenError) as no_client_err:
        build_client_assertion(reg_no_client)
    assert no_client_err.value.code == "missing_client_id"


@pytest.mark.django_db
def test_build_client_assertion_with_an_unreadable_key_is_a_retryable_error(settings: Any) -> None:
    """A wrong ENGAGE_SECRETS_KEY has its own code, and does not end a grade job at once."""
    rotate_tool_key()
    settings.ENGAGE_SECRETS_KEYS = (generate_key(),)
    with pytest.raises(LTIAdvantageTokenError) as error:
        build_client_assertion(_make_registration())
    assert error.value.code == "tool_key_unreadable"
    retryable, auth_failed, code, _detail = _handle_advantage_exception(error.value)
    assert (retryable, auth_failed, code) == (True, False, "tool_key_unreadable")


# ---------------------------------------------------------------------------------------------
# allowed_service_origins model validation & is_allowed_service_url
# ---------------------------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad_origins",
    [
        "https://tenant.instructure.com",
        [""],
        [123],
        ["ftp://tenant.instructure.com"],
        ["https://tenant.instructure.com/api"],
        ["https://user@tenant.instructure.com"],
        ["https://tenant.instructure.com?x=1"],
        ["https://tenant.instructure.com#frag"],
    ],
)
def test_lti_registration_clean_rejects_invalid_allowed_service_origins(bad_origins: Any) -> None:
    """Model clean rejects non-list, non-origin, pathful, or malformed service origins."""
    reg = _make_registration()
    reg.allowed_service_origins = bad_origins
    with pytest.raises(ValidationError):
        reg.full_clean()


@pytest.mark.django_db
def test_lti_registration_clean_normalizes_and_deduplicates_allowed_service_origins() -> None:
    """Valid origins are normalized (lowercased, default port and trailing slash stripped)."""
    reg = _make_registration()
    reg.allowed_service_origins = [
        "HTTPS://Tenant.Instructure.com:443/",
        "https://tenant.instructure.com",
        "http://localhost:8100/",
    ]
    reg.full_clean()
    assert reg.allowed_service_origins == [
        "https://tenant.instructure.com",
        "http://localhost:8100",
    ]


@pytest.mark.django_db
def test_is_allowed_service_url_rejects_malformed_and_oversize_urls(settings: Any) -> None:
    """Length > 1000, control chars, whitespace, fragments, userinfo, and traversal fail."""
    settings.DEBUG = True
    settings.ENGAGE_INSECURE_LOCAL = True
    reg = _make_registration()

    long_url = "https://lms.example.edu/" + ("a" * 980)
    assert len(long_url) > 1000
    assert is_allowed_service_url(long_url, reg) is False
    exact_1000 = "https://lms.example.edu/" + ("a" * (1000 - len("https://lms.example.edu/")))
    assert len(exact_1000) == 1000
    assert is_allowed_service_url(exact_1000, reg) is True

    bad_urls = [
        "",
        "https://lms.example.edu/nrps#frag",
        "https://user@lms.example.edu/nrps",
        "https://lms.example.edu/nrps\nHost: evil",
        "https://lms.example.edu/nrps with space",
        "https://lms.example.edu/nrps\\path",
        "https://lms.example.edu:0/nrps",
        "https://lms.example.edu/a/../b",
        "ftp://lms.example.edu/nrps",
        "/relative/nrps",
    ]
    for bad in bad_urls:
        assert is_allowed_service_url(bad, reg) is False, bad


@pytest.mark.django_db
def test_is_allowed_service_url_enforces_https_and_origin_rules(settings: Any) -> None:
    """Split origins, allowed_service_origins, subpath isolation, subdomains, and http rules."""
    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = False

    provider = LoginProvider.objects.create(
        kind="openedx",
        name="Campus",
        base_url="https://vanity.university.edu",
        client_id="oauth-1",
        client_secret_env="TEST_SECRET",
    )
    reg = _make_registration(
        issuer="https://canvas.instructure.com",
        auth_login_url="https://sso.canvaslms.com/api/lti/authorize_redirect",
        auth_token_url="https://token.canvaslms.com/login/oauth2/token",
        platform_jwks_url="https://jwks.canvaslms.com/api/lti/security/jwks",
        login_provider=provider,
        allowed_service_origins=["https://school.instructure.com"],
    )

    assert is_allowed_service_url("https://canvas.instructure.com/api/lti/courses/1/names", reg)
    assert is_allowed_service_url("https://sub.canvas.instructure.com/api/lti/names", reg)
    assert is_allowed_service_url("https://sso.canvaslms.com/api/lti/names", reg)
    assert is_allowed_service_url("https://token.canvaslms.com/api/lti/names", reg)
    assert is_allowed_service_url("https://jwks.canvaslms.com/api/lti/names", reg)
    assert is_allowed_service_url("https://vanity.university.edu/api/lti/names", reg)
    assert is_allowed_service_url("https://school.instructure.com/api/lti/names", reg)

    # No wildcard subdomains for non-issuer origins, and no sibling tenants
    assert is_allowed_service_url("https://sub.school.instructure.com/api/lti", reg) is False
    assert is_allowed_service_url("https://other.instructure.com/api/lti", reg) is False
    assert is_allowed_service_url("https://sub.sso.canvaslms.com/api/lti", reg) is False
    assert is_allowed_service_url("https://sub.token.canvaslms.com/api/lti", reg) is False
    assert is_allowed_service_url("https://sub.jwks.canvaslms.com/api/lti", reg) is False
    assert is_allowed_service_url("https://sub.vanity.university.edu/api/lti", reg) is False

    # HTTP downgrade is refused even with DEBUG=True & ENGAGE_INSECURE_LOCAL=True
    settings.DEBUG = True
    settings.ENGAGE_INSECURE_LOCAL = True
    assert is_allowed_service_url("http://canvas.instructure.com/api/lti", reg) is False
    assert is_allowed_service_url("http://school.instructure.com/api/lti", reg) is False
    assert is_allowed_service_url("http://token.canvaslms.com/api/lti", reg) is False

    # HTTP works only when DEBUG is True AND matched origin uses http
    http_reg = _make_registration(
        issuer="http://localhost:8100",
        client_id="local-moodle",
        auth_login_url="http://localhost:8100/mod/lti/auth.php",
        auth_token_url="http://localhost:8100/mod/lti/token.php",
        platform_jwks_url="http://localhost:8100/mod/lti/certs.php",
        allowed_service_origins=["http://tenant.local:8200"],
    )
    assert is_allowed_service_url("http://localhost:8100/mod/lti/services.php", http_reg) is True
    assert is_allowed_service_url("http://tenant.local:8200/nrps", http_reg) is True
    settings.DEBUG = False
    # Even with ENGAGE_INSECURE_LOCAL=True, Advantage HTTP calls require DEBUG=True.
    settings.ENGAGE_INSECURE_LOCAL = True
    assert is_allowed_service_url("http://localhost:8100/mod/lti/services.php", http_reg) is False
    assert is_allowed_service_url("http://tenant.local:8200/nrps", http_reg) is False
    settings.ENGAGE_INSECURE_LOCAL = False
    assert is_allowed_service_url("http://localhost:8100/mod/lti/services.php", http_reg) is False
    assert is_allowed_service_url("http://tenant.local:8200/nrps", http_reg) is False


@pytest.mark.django_db
def test_is_allowed_service_url_enforces_subpath_and_ip_literal_rules() -> None:
    """Subpath issuer isolates sibling paths; IP literal issuers do not allow subdomains."""
    subpath_reg = _make_registration(
        issuer="https://lms.edu/siteA",
        client_id="site-a",
        auth_login_url="https://lms.edu/siteA/mod/lti/auth.php",
        auth_token_url="https://lms.edu/siteA/mod/lti/token.php",
        platform_jwks_url="https://lms.edu/siteA/mod/lti/certs.php",
    )
    assert is_allowed_service_url("https://lms.edu/siteA/mod/lti/services.php", subpath_reg) is True
    assert (
        is_allowed_service_url("https://lms.edu/siteB/mod/lti/services.php", subpath_reg) is False
    )

    ip_reg = _make_registration(
        issuer="https://192.0.2.10",
        client_id="ip-client",
        auth_login_url="https://192.0.2.10/auth",
        auth_token_url="https://192.0.2.10/token",
        platform_jwks_url="https://192.0.2.10/jwks",
    )
    assert is_allowed_service_url("https://192.0.2.10/nrps", ip_reg) is True
    assert is_allowed_service_url("https://sub.192.0.2.10/nrps", ip_reg) is False

    lp = LoginProvider.objects.create(
        kind="openedx",
        name="Subpath Portal",
        base_url="https://portal.edu/campusA",
        client_id="lp-subpath",
        client_secret_env="LP_SUBPATH_SECRET",
    )
    lp_reg = _make_registration(
        issuer="https://canvas.example.edu",
        client_id="lp-subpath-client",
        auth_login_url="https://canvas.example.edu/auth",
        auth_token_url="https://canvas.example.edu/token",
        platform_jwks_url="https://canvas.example.edu/jwks",
        login_provider=lp,
    )
    assert is_allowed_service_url("https://portal.edu/campusA/api/lti/nrps", lp_reg) is True
    assert is_allowed_service_url("https://portal.edu/campusB/api/lti/nrps", lp_reg) is False


# ---------------------------------------------------------------------------------------------
# fetch_service_token
# ---------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_fetch_service_token_rejects_disabled_registration_before_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A disabled registration fails before reading cache or making any outbound request."""
    rotate_tool_key()
    reg = _make_registration(enabled=False)
    called = False

    def fail_if_called(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("Should not touch HTTP")

    monkeypatch.setattr("engage.lti.advantage.guarded_request", fail_if_called)
    monkeypatch.setattr(requests.Session, "request", fail_if_called)

    # Even if cache somehow has an entry, enabled=False must reject first
    monkeypatch.setattr(cache, "get", lambda *a, **kw: "cached-should-not-be-used")
    with pytest.raises(LTIAdvantageTokenError) as exc:
        fetch_service_token(reg, [NRPS_SCOPE])
    assert exc.value.code == "registration_disabled"
    assert called is False


@pytest.mark.django_db
def test_fetch_service_token_caches_valid_token_and_handles_url_change(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any]
) -> None:
    """Dynamic registrations use guarded_request, cache >= 5s TTL, and miss if token URL changes."""
    tool_key = rotate_tool_key()
    assert tool_key is not None
    server = local_server()
    issued_tokens = iter(["tok-1", "tok-2"])

    def responder(req: RecordedRequest) -> StubResponse:
        form = parse_qs(req.body.decode("utf-8"))
        assert form["grant_type"] == ["client_credentials"]
        assert form["client_assertion_type"] == [
            "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
        ]
        assert form["scope"] == [f"{AGS_LINEITEM_SCOPE} {NRPS_SCOPE}"]
        assertion = form["client_assertion"][0]
        public_key = RSAAlgorithm.from_jwk(json.dumps(tool_key.public_jwk))
        assert isinstance(public_key, RSAPublicKey)
        claims = jwt.decode(
            assertion,
            public_key,
            algorithms=["RS256"],
            audience=f"http://lms.example.test:{server.port}{req.path}",
            issuer="dyn-client",
        )
        assert "nbf" not in claims
        return StubResponse(
            200,
            json.dumps(
                {
                    "access_token": next(issued_tokens),
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "scope": f"{NRPS_SCOPE} {AGS_LINEITEM_SCOPE}",
                }
            ).encode("utf-8"),
        )

    server.responder = responder
    monkeypatch.setattr("engage.http_guard.resolve_pinned", lambda host, port, **kw: ["127.0.0.1"])
    monkeypatch.setenv("DJANGO_DEBUG", "1")
    from django.test import override_settings

    with override_settings(DEBUG=True, ENGAGE_DR_ALLOW_PRIVATE_HOSTS=True):
        reg = _make_registration(
            issuer=f"http://lms.example.test:{server.port}",
            client_id="dyn-client",
            auth_login_url=f"http://lms.example.test:{server.port}/auth",
            auth_token_url=f"http://lms.example.test:{server.port}/token",
            platform_jwks_url=f"http://lms.example.test:{server.port}/jwks",
            source=LTIRegistration.Source.DYNAMIC,
        )
        first = fetch_service_token(reg, [NRPS_SCOPE, AGS_LINEITEM_SCOPE])
        second = fetch_service_token(reg, [AGS_LINEITEM_SCOPE, NRPS_SCOPE])
        assert first == "tok-1"
        assert second == "tok-1"
        assert len(server.requests) == 1

        # Changing auth_token_url misses the cache
        reg.auth_token_url = f"http://lms.example.test:{server.port}/token-v2"
        third = fetch_service_token(reg, [NRPS_SCOPE, AGS_LINEITEM_SCOPE])
        assert third == "tok-2"
        assert len(server.requests) == 2


@pytest.mark.django_db
def test_token_cache_key_isolates_issuer_and_client_id_changes() -> None:
    """Changing registration issuer, client_id, or auth_token_url produces distinct cache keys."""
    from engage.lti.advantage import _token_cache_key

    reg = _make_registration()
    scopes = (NRPS_SCOPE,)
    base_key = _token_cache_key(reg, reg.auth_token_url, scopes)

    reg.issuer = "https://other-lms.example.edu"
    assert _token_cache_key(reg, reg.auth_token_url, scopes) != base_key

    reg.issuer = "https://lms.example.edu"
    reg.client_id = "other-client"
    assert _token_cache_key(reg, reg.auth_token_url, scopes) != base_key

    reg.client_id = "client-1"
    assert _token_cache_key(reg, "https://lms.example.edu/token-v2", scopes) != base_key


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("expires_in", "should_cache"),
    [
        (34, False),  # 34 - 30 = 4 < 5 -> not cached
        (35, True),  # 35 - 30 = 5 >= 5 -> cached
        (10, False),  # clamped to 0 -> not cached
        (True, True),  # bool defaults to 60 -> 30s TTL -> cached
        ("invalid", True),  # invalid defaults to 60 -> 30s TTL -> cached
        (None, True),  # missing defaults to 60 -> 30s TTL -> cached
    ],
)
def test_fetch_service_token_ttl_threshold_and_defensive_expires_in(
    monkeypatch: pytest.MonkeyPatch, expires_in: Any, should_cache: bool
) -> None:
    """Tokens with computed TTL < 5s are never cached; invalid/bool expires_in defaults to 60."""
    rotate_tool_key()
    reg = _make_registration(source=LTIRegistration.Source.DYNAMIC)
    counter = 0

    def fake_guarded(*args: Any, **kwargs: Any) -> GuardedResponse:
        nonlocal counter
        counter += 1
        payload: dict[str, Any] = {"access_token": f"tok-{counter}", "scope": NRPS_SCOPE}
        if expires_in is not None:
            payload["expires_in"] = expires_in
        return GuardedResponse(200, json.dumps(payload).encode("utf-8"), {})

    monkeypatch.setattr("engage.lti.advantage.guarded_request", fake_guarded)

    t1 = fetch_service_token(reg, [NRPS_SCOPE])
    t2 = fetch_service_token(reg, [NRPS_SCOPE])
    assert t1 == "tok-1"
    if should_cache:
        assert t2 == "tok-1"
        assert counter == 1
    else:
        assert t2 == "tok-2"
        assert counter == 2


@pytest.mark.django_db
def test_fetch_service_token_validates_granted_scopes_and_redacts_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mismatched/empty granted scope fails; error strings never leak assertion or token."""
    tool_key = rotate_tool_key()
    assert tool_key is not None
    reg = _make_registration(source=LTIRegistration.Source.DYNAMIC)

    # 1. Empty granted scope fails
    monkeypatch.setattr(
        "engage.lti.advantage.guarded_request",
        lambda *a, **kw: GuardedResponse(
            200, json.dumps({"access_token": "secret-tok", "scope": ""}).encode(), {}
        ),
    )
    with pytest.raises(LTIAdvantageTokenError) as empty_err:
        fetch_service_token(reg, [NRPS_SCOPE])
    assert empty_err.value.code == "missing_granted_scope"
    assert "secret-tok" not in str(empty_err.value)
    assert "BEGIN PRIVATE KEY" not in str(empty_err.value)

    # 2. Unrelated single scope fails
    monkeypatch.setattr(
        "engage.lti.advantage.guarded_request",
        lambda *a, **kw: GuardedResponse(
            200,
            json.dumps({"access_token": "secret-tok", "scope": AGS_READONLY_SCOPE}).encode(),
            {},
        ),
    )
    with pytest.raises(LTIAdvantageTokenError) as mismatch_err:
        fetch_service_token(reg, [NRPS_SCOPE])
    assert mismatch_err.value.code == "scope_mismatch"

    # 3. Multi-scope request accepts platform granting a subset of requested scopes
    monkeypatch.setattr(
        "engage.lti.advantage.guarded_request",
        lambda *a, **kw: GuardedResponse(
            200,
            json.dumps({"access_token": "partial-ok", "scope": AGS_READONLY_SCOPE}).encode(),
            {},
        ),
    )
    assert fetch_service_token(reg, [AGS_LINEITEM_SCOPE, AGS_READONLY_SCOPE]) == "partial-ok"

    # 4. Omitted scope field is accepted per RFC 6749
    monkeypatch.setattr(
        "engage.lti.advantage.guarded_request",
        lambda *a, **kw: GuardedResponse(
            200, json.dumps({"access_token": "no-scope-ok"}).encode(), {}
        ),
    )
    assert fetch_service_token(reg, [NRPS_SCOPE], force_refresh=True) == "no-scope-ok"

    # 5. HTTP 400/500 never leaks assertion
    captured_body = b""

    def reject_with_400(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        nonlocal captured_body
        captured_body = kwargs["body"]
        return GuardedResponse(400, b'{"error": "invalid_client"}', {})

    monkeypatch.setattr("engage.lti.advantage.guarded_request", reject_with_400)
    with pytest.raises(LTIAdvantageTokenError) as http_err:
        fetch_service_token(reg, [NRPS_SCOPE], force_refresh=True)
    sent_assertion = parse_qs(captured_body.decode("utf-8"))["client_assertion"][0]
    assert http_err.value.code == "token_rejected"
    assert http_err.value.status_code == 400
    assert sent_assertion not in str(http_err.value)
    assert sent_assertion not in repr(http_err.value)


@pytest.mark.django_db
def test_fetch_service_token_dynamic_ssrf_vs_manual_session(
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    """Dynamic registrations (even with trusted_internal_jwks_url) always use guarded_request."""
    rotate_tool_key()

    dyn_reg = _make_registration(
        client_id="dyn-ssrf",
        auth_token_url="https://127.0.0.1/token",
        trusted_internal_jwks_url="http://moodle.internal/jwks",
        source=LTIRegistration.Source.DYNAMIC,
    )
    guarded_mock = mock.Mock(side_effect=GuardError(http_guard.REASON_HOST_REFUSED))
    monkeypatch.setattr("engage.lti.advantage.guarded_request", guarded_mock)
    with pytest.raises(LTIAdvantageTokenError) as dyn_err:
        fetch_service_token(dyn_reg, [NRPS_SCOPE])
    assert dyn_err.value.code == "token_request_failed"
    assert guarded_mock.call_count == 1

    # Also verify advantage_request routes both token and NRPS/AGS calls through guarded_request
    # when trusted_internal_jwks_url is set on a dynamic registration.
    guarded_urls: list[str] = []

    def fake_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        guarded_urls.append(url)
        if url == dyn_reg.auth_token_url:
            return GuardedResponse(
                200, json.dumps({"access_token": "dyn-tok", "expires_in": 300}).encode(), {}
            )
        return GuardedResponse(200, b'{"members": []}', {})

    monkeypatch.setattr("engage.lti.advantage.guarded_request", fake_guarded)
    resp = advantage_request(
        dyn_reg,
        "GET",
        "https://lms.example.edu/nrps",
        scopes=[NRPS_SCOPE],
    )
    assert resp.status_code == 200
    assert guarded_urls == ["https://127.0.0.1/token", "https://lms.example.edu/nrps"]

    # A manual registration may also be private and plain http under DEBUG, and may compress
    settings.DEBUG = True
    settings.ENGAGE_INSECURE_LOCAL = True
    manual_reg = _make_registration(
        client_id="manual-1",
        issuer="http://intranet.local",
        auth_login_url="http://intranet.local/auth",
        auth_token_url="http://intranet.local/token",
        platform_jwks_url="http://intranet.local/jwks",
        trusted_internal_jwks_url="http://intranet.local/jwks",
        source=LTIRegistration.Source.MANUAL,
    )
    manual_mock = mock.Mock(
        return_value=GuardedResponse(
            200, json.dumps({"access_token": "manual-tok", "expires_in": 120}).encode(), {}
        )
    )
    monkeypatch.setattr("engage.lti.advantage.guarded_request", manual_mock)
    assert fetch_service_token(manual_reg, [NRPS_SCOPE]) == "manual-tok"
    assert manual_mock.call_args.args == ("POST", "http://intranet.local/token")
    limits = {k: v for k, v in manual_mock.call_args.kwargs.items() if k not in {"headers", "body"}}
    assert limits == {
        "max_bytes": 64 * 1024,
        "allow_http": True,
        "allow_private": True,
        "timeout": (5.0, 10.0),
        "total_deadline": 30.0,
        "decode_content": True,
    }


@pytest.mark.django_db
def test_manual_registration_requires_https_in_prod(settings: Any) -> None:
    """Plain http is refused in production, even with trusted_internal_jwks_url."""
    rotate_tool_key()
    settings.DEBUG = False
    settings.ENGAGE_INSECURE_LOCAL = False

    manual_http_reg = _make_registration(
        client_id="manual-http-prod",
        issuer="http://intranet.local",
        auth_login_url="http://intranet.local/auth",
        auth_token_url="http://intranet.local/token",
        platform_jwks_url="http://intranet.local/jwks",
        trusted_internal_jwks_url="http://intranet.local/jwks",
        source=LTIRegistration.Source.MANUAL,
    )
    # ENGAGE_INSECURE_LOCAL does not change that while DEBUG is off
    settings.ENGAGE_INSECURE_LOCAL = True
    with pytest.raises(LTIAdvantageTokenError) as http_insecure_err:
        fetch_service_token(manual_http_reg, [NRPS_SCOPE])
    assert http_insecure_err.value.code == "invalid_url"
    with pytest.raises(LTIAdvantageError) as service_insecure_err:
        advantage_request(manual_http_reg, "GET", "http://intranet.local/nrps", scopes=[NRPS_SCOPE])
    assert service_insecure_err.value.code == "disallowed_service_url"

    settings.ENGAGE_INSECURE_LOCAL = False
    with pytest.raises(LTIAdvantageTokenError) as http_err:
        fetch_service_token(manual_http_reg, [NRPS_SCOPE])
    assert http_err.value.code == "invalid_url"


# ---------------------------------------------------------------------------------------------
# advantage_request
# ---------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_advantage_request_refuses_off_origin_url_without_fetching_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Off-origin service URL is refused before fetching a token or sending any request."""
    rotate_tool_key()
    reg = _make_registration(source=LTIRegistration.Source.DYNAMIC)
    token_mock = mock.Mock()
    monkeypatch.setattr("engage.lti.advantage.fetch_service_token", token_mock)

    with pytest.raises(LTIAdvantageError) as err:
        advantage_request(reg, "GET", "https://evil.example/nrps", scopes=[NRPS_SCOPE])
    assert err.value.code == "disallowed_service_url"
    token_mock.assert_not_called()


@pytest.mark.django_db
def test_advantage_request_retries_once_on_401_with_cache_eviction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP 401 evicts cached token, fetches a new one via force_refresh, and retries once."""
    rotate_tool_key()
    reg = _make_registration(source=LTIRegistration.Source.DYNAMIC)

    token_calls = 0
    service_auth_headers: list[str] = []

    def fake_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        nonlocal token_calls
        if url == reg.auth_token_url:
            token_calls += 1
            return GuardedResponse(
                200,
                json.dumps({"access_token": f"tok-{token_calls}", "expires_in": 300}).encode(),
                {},
            )
        service_auth_headers.append(kwargs["headers"]["Authorization"])
        if len(service_auth_headers) == 1:
            return GuardedResponse(401, b'{"error": "expired"}', {})
        return GuardedResponse(
            200,
            b'{"members": []}',
            {
                "link": (
                    '<https://lms.example.edu/nrps?p=2>; rel="next", '
                    '<https://lms.example.edu/nrps?p=0>; rel="prev"'
                )
            },
        )

    monkeypatch.setattr("engage.lti.advantage.guarded_request", fake_guarded)

    resp = advantage_request(
        reg,
        "GET",
        "https://lms.example.edu/mod/lti/services.php/CourseSection/1/bindings/memberships",
        scopes=[NRPS_SCOPE],
        headers={"Authorization": "Bearer caller-should-not-win"},
    )
    assert isinstance(resp, AdvantageResponse)
    assert resp.status_code == 200
    assert token_calls == 2
    assert service_auth_headers == ["Bearer tok-1", "Bearer tok-2"]
    assert 'rel="next"' in resp.headers["link"] and 'rel="prev"' in resp.headers["link"]

    # If the platform returns 401 twice, do not loop infinitely
    service_auth_headers.clear()

    def double_401_guarded(method: str, url: str, **kwargs: Any) -> GuardedResponse:
        if url == reg.auth_token_url:
            return GuardedResponse(
                200, json.dumps({"access_token": "tok-x", "expires_in": 300}).encode(), {}
            )
        service_auth_headers.append(kwargs["headers"]["Authorization"])
        return GuardedResponse(401, b"", {})

    monkeypatch.setattr("engage.lti.advantage.guarded_request", double_401_guarded)
    double_401 = advantage_request(
        reg,
        "GET",
        "https://lms.example.edu/mod/lti/services.php/CourseSection/1/bindings/memberships",
        scopes=[NRPS_SCOPE],
    )
    assert double_401.status_code == 401
    assert len(service_auth_headers) == 2


@pytest.mark.django_db
def test_advantage_request_manual_session_preserves_duplicate_link_headers_and_json_body(
    local_server: Callable[..., Any], settings: Any
) -> None:
    """A manual registration sends the JSON body and folds duplicate Link headers."""
    settings.DEBUG = True
    settings.ENGAGE_INSECURE_LOCAL = True
    rotate_tool_key()

    server = local_server()

    def responder(req: RecordedRequest) -> StubResponse:
        if req.path == "/token":
            return StubResponse(
                200,
                json.dumps({"access_token": "manual-access", "expires_in": 300}).encode("utf-8"),
            )
        assert req.headers["authorization"] == "Bearer manual-access"
        assert req.headers["content-type"] == "application/json"
        assert json.loads(req.body.decode("utf-8")) == {"scoreGiven": 10}
        return StubResponse(
            200,
            b'{"ok": true}',
            headers=[
                ("Content-Type", "application/json"),
                ("Link", f'<http://127.0.0.1:{server.port}/ags?page=2>; rel="next"'),
                ("Link", f'<http://127.0.0.1:{server.port}/ags?page=0>; rel="prev"'),
            ],
        )

    server.responder = responder
    reg = _make_registration(
        issuer=f"http://127.0.0.1:{server.port}",
        client_id="manual-http",
        auth_login_url=f"http://127.0.0.1:{server.port}/auth",
        auth_token_url=f"http://127.0.0.1:{server.port}/token",
        platform_jwks_url=f"http://127.0.0.1:{server.port}/jwks",
        source=LTIRegistration.Source.MANUAL,
    )

    response = advantage_request(
        reg,
        "POST",
        f"http://127.0.0.1:{server.port}/ags/lineitems/1/scores",
        scopes=[AGS_LINEITEM_SCOPE],
        json_body={"scoreGiven": 10},
    )
    assert response.status_code == 200
    assert response.body == b'{"ok": true}'
    assert response.headers["link"] == (
        f'<http://127.0.0.1:{server.port}/ags?page=2>; rel="next", '
        f'<http://127.0.0.1:{server.port}/ags?page=0>; rel="prev"'
    )


@pytest.mark.django_db
def test_advantage_request_manual_session_rejects_oversize_and_redirect(
    monkeypatch: pytest.MonkeyPatch, local_server: Callable[..., Any], settings: Any
) -> None:
    """A manual registration rejects 3xx redirects and oversize 200 responses."""
    settings.DEBUG = True
    settings.ENGAGE_INSECURE_LOCAL = True
    rotate_tool_key()

    server = local_server()
    reg = _make_registration(
        issuer=f"http://127.0.0.1:{server.port}",
        client_id="manual-caps",
        auth_login_url=f"http://127.0.0.1:{server.port}/auth",
        auth_token_url=f"http://127.0.0.1:{server.port}/token",
        platform_jwks_url=f"http://127.0.0.1:{server.port}/jwks",
        source=LTIRegistration.Source.MANUAL,
    )

    server.responder = lambda req: (
        StubResponse(200, json.dumps({"access_token": "m-tok", "expires_in": 300}).encode())
        if req.path == "/token"
        else StubResponse(302, headers={"Location": f"http://127.0.0.1:{server.port}/other"})
    )
    with pytest.raises(LTIAdvantageError) as redirect_err:
        advantage_request(reg, "GET", f"http://127.0.0.1:{server.port}/nrps", scopes=[NRPS_SCOPE])
    assert redirect_err.value.code == "service_redirect"

    server.responder = lambda req: (
        StubResponse(200, json.dumps({"access_token": "m-tok", "expires_in": 300}).encode())
        if req.path == "/token"
        else StubResponse(200, b"x" * 2048)
    )
    with pytest.raises(LTIAdvantageError) as size_err:
        advantage_request(
            reg,
            "GET",
            f"http://127.0.0.1:{server.port}/nrps",
            scopes=[NRPS_SCOPE],
            max_bytes=512,
        )
    assert size_err.value.code == "response_too_large"


@pytest.mark.django_db
def test_advantage_request_guarded_transport_maps_response_too_large() -> None:
    """Guarded dynamic registrations surface ResponseTooLarge as response_too_large."""
    rotate_tool_key()
    reg = _make_registration(source=LTIRegistration.Source.DYNAMIC)
    with (
        mock.patch("engage.lti.advantage.fetch_service_token", return_value="tok"),
        mock.patch(
            "engage.lti.advantage.guarded_request",
            side_effect=http_guard.ResponseTooLarge(1024),
        ),
    ):
        with pytest.raises(LTIAdvantageError) as exc_info:
            advantage_request(
                reg,
                "GET",
                f"{reg.issuer}/nrps",
                scopes=[NRPS_SCOPE],
                max_bytes=1024,
            )
    assert exc_info.value.code == "response_too_large"


# ---------------------------------------------------------------------------------------------
# Manually registered platforms over real sockets
# ---------------------------------------------------------------------------------------------

SCORE = {"scoreGiven": 1.0, "scoreMaximum": 1.0, "userId": "42"}
GZIP = {"Content-Encoding": "gzip"}


def _token(_request: RecordedRequest) -> StubResponse:
    """Issue a service token that Engage caches."""
    return StubResponse(200, json.dumps({"access_token": "tok", "expires_in": 300}).encode())


@pytest.fixture
def manual_platform(local_server: Callable[..., Any], settings: Any) -> Callable[..., Any]:
    """Return a factory for a local LMS and the manual registration that points at it."""
    settings.DEBUG = True
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = False  # manual platforms need no such switch
    rotate_tool_key()

    def make(scores: Any, token: Any = _token) -> tuple[Any, LTIRegistration]:
        server = local_server()
        server.responder = lambda req: token(req) if req.path == "/token" else scores(req)
        site = f"http://127.0.0.1:{server.port}"
        return server, _make_registration(
            issuer=site,
            auth_login_url=f"{site}/auth",
            auth_token_url=f"{site}/token",
            platform_jwks_url=f"{site}/jwks",
        )

    return make


def _post_score(registration: LTIRegistration, **kwargs: Any) -> AdvantageResponse:
    """Send one score to the platform."""
    return advantage_request(
        registration,
        "POST",
        f"{registration.issuer}/ags/1/scores?type_id=7",
        scopes=[AGS_LINEITEM_SCOPE],
        headers={"Content-Type": "application/vnd.ims.lis.v1.score+json"},
        json_body=SCORE,
        **kwargs,
    )


def _paths(server: Any) -> list[str]:
    """Return the paths a server was asked for, without queries."""
    return [request.path.split("?")[0] for request in server.requests]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "status", [200, 201, 202, 204, 400, 403, 404, 408, 409, 415, 422, 429, 500, 502, 503]
)
def test_manual_score_is_sent_once_and_the_status_comes_back(
    manual_platform: Callable[..., Any], status: int
) -> None:
    """Every status except 401 is returned as it is, after exactly one POST of the score."""
    body = b"" if status == 204 else b'{"resultUrl": "r"}'
    server, registration = manual_platform(
        lambda _req: StubResponse(status, body, headers={"Retry-After": "9"})
    )
    response = _post_score(registration)
    assert (response.status_code, response.body) == (status, body)
    assert response.headers["retry-after"] == "9"
    assert _paths(server) == ["/token", "/ags/1/scores"]
    sent = server.requests[1]
    assert sent.path == "/ags/1/scores?type_id=7"
    assert json.loads(sent.body) == SCORE
    assert sent.headers["authorization"] == "Bearer tok"
    assert sent.headers["content-type"] == "application/vnd.ims.lis.v1.score+json"
    assert sent.headers["accept"] == "application/json"

    _post_score(registration)
    assert _paths(server)[2:] == ["/ags/1/scores"]  # the token is reused


@pytest.mark.django_db
@pytest.mark.parametrize("encoded", [False, True])
def test_manual_score_retries_once_with_a_new_token_on_401(
    manual_platform: Callable[..., Any], encoded: bool
) -> None:
    """A 401 refreshes the token and repeats the score once, and a second 401 is returned."""
    body = gzip.compress(b"expired") if encoded else b"expired"
    server, registration = manual_platform(
        lambda _req: StubResponse(401, body, headers=GZIP if encoded else {})
    )
    response = _post_score(registration)
    assert (response.status_code, response.body) == (401, b"expired")
    assert _paths(server) == ["/token", "/ags/1/scores"] * 2


@pytest.mark.django_db
@pytest.mark.parametrize("status", [200, 422, 503])
def test_manual_response_that_the_platform_compresses_unasked_is_read(
    manual_platform: Callable[..., Any], status: int
) -> None:
    """A platform that always compresses still works, or a recorded score would be sent again."""
    server, registration = manual_platform(
        lambda _req: StubResponse(status, gzip.compress(b'{"ok": true}'), headers=GZIP),
        lambda req: StubResponse(200, gzip.compress(_token(req).body), headers=GZIP),
    )
    response = _post_score(registration)
    assert (response.status_code, response.body) == (status, b'{"ok": true}')
    assert _paths(server) == ["/token", "/ags/1/scores"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("answer", "code", "status_code"),
    [
        (StubResponse(301, headers={"Location": "/other"}), "service_redirect", 301),
        (StubResponse(302, headers={"Location": "/other"}), "service_redirect", 302),
        (StubResponse(307, headers={"Location": "/other"}), "service_redirect", 307),
        (StubResponse(304), "service_redirect", 304),
        (StubResponse(200, b"x" * 2048), "response_too_large", 200),
        (StubResponse(200, chunks=[b"x" * 600] * 4), "response_too_large", 200),
        (StubResponse(201, gzip.compress(b"x" * 2048), GZIP), "response_too_large", 201),
        (StubResponse(200, b"not gzip", headers=GZIP), "service_request_failed", None),
        (
            StubResponse(200, b"cut", headers={"Content-Length": "9"}),
            "service_request_failed",
            None,
        ),
    ],
)
def test_manual_answer_that_is_not_usable_is_reported_after_one_post(
    manual_platform: Callable[..., Any], answer: StubResponse, code: str, status_code: int | None
) -> None:
    """The error codes decide whether a grade job retries, so they are part of the contract."""
    server, registration = manual_platform(lambda _req: answer)
    with pytest.raises(LTIAdvantageError) as error:
        _post_score(registration, max_bytes=1024)
    assert (error.value.code, error.value.status_code) == (code, status_code)
    retryable, auth_failed, job_code, _detail = _handle_advantage_exception(error.value)
    assert (retryable, auth_failed, job_code) == (True, False, code)
    assert _paths(server) == ["/token", "/ags/1/scores"]


@pytest.mark.django_db
def test_manual_error_status_with_a_huge_body_keeps_its_status(
    manual_platform: Callable[..., Any],
) -> None:
    """The status of an error answer matters more than its body."""
    _server, registration = manual_platform(lambda _req: StubResponse(503, b"x" * 2048))
    response = _post_score(registration, max_bytes=1024)
    assert (response.status_code, response.body) == (503, b"")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("answer", "code", "status_code"),
    [
        (StubResponse(302, headers={"Location": "/other"}), "service_redirect", 302),
        (StubResponse(200, b"x" * 70_000), "response_too_large", 200),
        (StubResponse(401, b"{}"), "token_rejected", 401),
        (StubResponse(503, b"{}"), "token_rejected", 503),
        (StubResponse(200, b"cut", headers={"Content-Length": "9"}), "token_request_failed", None),
    ],
)
def test_manual_token_failure_keeps_its_code_and_sends_no_score(
    manual_platform: Callable[..., Any], answer: StubResponse, code: str, status_code: int | None
) -> None:
    """A failed token request is reported by its own code, and no score leaves Engage."""
    server, registration = manual_platform(lambda _req: StubResponse(500), lambda _req: answer)
    with pytest.raises(LTIAdvantageTokenError) as error:
        _post_score(registration)
    assert (error.value.code, error.value.status_code) == (code, status_code)
    assert _paths(server) == ["/token"]


@pytest.mark.django_db
def test_manual_score_is_not_repeated_when_the_platform_hangs_up(
    manual_platform: Callable[..., Any],
) -> None:
    """The platform may have recorded the score, so only the grade job decides about a retry."""
    received: list[bytes] = []
    listener = socket.create_server(("127.0.0.1", 0))

    def hang_up() -> None:
        while True:
            try:
                connection, _peer = listener.accept()
            except OSError:
                return
            received.append(connection.recv(65536))
            connection.close()

    threading.Thread(target=hang_up, daemon=True).start()
    _server, registration = manual_platform(lambda _req: StubResponse(500))
    fetch_service_token(registration, [AGS_LINEITEM_SCOPE])
    registration.issuer = f"http://127.0.0.1:{listener.getsockname()[1]}"
    try:
        with mock.patch("engage.lti.advantage.fetch_service_token", return_value="tok"):
            with pytest.raises(LTIAdvantageError) as error:
                _post_score(registration)
    finally:
        listener.close()
    assert error.value.code == "service_request_failed"
    assert len(received) == 1


@pytest.mark.parametrize(
    ("failure", "attempts"),
    [
        (ProtocolError("Connection aborted."), 1),
        (ReadTimeoutError(mock.Mock(), "/scores", "Read timed out."), 1),
        (ConnectionResetError(), 1),
        (NewConnectionError(mock.Mock(), "refused"), 2),
        (ConnectTimeoutError(mock.Mock(), "timed out"), 2),
    ],
)
def test_manual_score_goes_to_a_second_address_only_if_it_was_never_sent(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, attempts: int
) -> None:
    """A host with two addresses must not record one score twice."""
    answers = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))
        for address in ("10.0.0.5", "10.0.0.6")
    ]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: answers)
    with (
        mock.patch("engage.http_guard._connection_pool") as pool,
        pytest.raises(LTIAdvantageError) as error,
    ):
        pool.return_value.urlopen.side_effect = failure
        _send_manual_request(
            "POST",
            "https://lms.example.edu/scores",
            headers={},
            body=b"{}",
            max_bytes=1024,
            timeout=(5.0, 15.0),
        )
    assert error.value.code == "service_request_failed"
    assert pool.return_value.urlopen.call_count == attempts


@pytest.mark.django_db
def test_manual_request_ignores_proxy_settings_and_netrc(
    manual_platform: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """Neither a proxy nor stored credentials from the environment touch an LTI request."""
    netrc = tmp_path / "netrc"
    netrc.write_text("machine 127.0.0.1 login someone password else\n")
    monkeypatch.setenv("NETRC", str(netrc))
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    server, registration = manual_platform(lambda _req: StubResponse(200, b"{}"))
    assert _post_score(registration).status_code == 200
    assert "authorization" not in server.requests[0].headers
    assert server.requests[1].headers["authorization"] == "Bearer tok"


@pytest.mark.django_db
def test_manual_platform_that_drips_its_answer_cannot_hold_the_worker(
    manual_platform: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The total deadline counts wall-clock time, not the 8 KB blocks that arrive."""

    def drip() -> Iterator[bytes]:
        for _ in range(16):
            time.sleep(0.25)
            yield b"x"

    monkeypatch.setattr("engage.lti.advantage.TOTAL_MANUAL_DEADLINE_SECONDS", 0.6)
    _server, registration = manual_platform(lambda _req: StubResponse(200, chunks=drip()))
    fetch_service_token(registration, [AGS_LINEITEM_SCOPE])
    started = time.monotonic()
    with pytest.raises(LTIAdvantageError) as error:
        _post_score(registration)
    assert error.value.code == "service_request_failed"
    assert time.monotonic() - started < 2.0


@pytest.mark.django_db
@pytest.mark.parametrize("trusted", [True, False])
def test_manual_platform_with_a_private_ca_needs_the_ca_bundle(
    local_server: Callable[..., Any],
    self_signed_cert: Callable[..., tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
    trusted: bool,
) -> None:
    """REQUESTS_CA_BUNDLE covers manual platforms too, and TLS is still checked without it."""
    settings.DEBUG = False
    rotate_tool_key()
    certificate = self_signed_cert("lms.example.test")
    server = local_server(certificate)
    server.responder = _token
    if trusted:
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", certificate[0])
    real = socket.getaddrinfo
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda _host, port, *a, **kw: real("127.0.0.1", port, *a, **kw)
    )
    site = f"https://lms.example.test:{server.port}"
    registration = _make_registration(issuer=site, auth_token_url=f"{site}/token")
    if trusted:
        assert fetch_service_token(registration, [NRPS_SCOPE]) == "tok"
        return
    with pytest.raises(LTIAdvantageTokenError) as error:
        fetch_service_token(registration, [NRPS_SCOPE])
    assert error.value.code == "token_request_failed"
    assert server.requests == []


@pytest.mark.django_db
@pytest.mark.parametrize("source", LTIRegistration.Source.values)
def test_transport_failure_names_the_kind_of_error_and_not_its_text(
    local_server: Callable[..., Any],
    self_signed_cert: Callable[..., tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
    source: str,
) -> None:
    """An untrusted certificate looks different from a closed port in the grade job's row."""
    settings.DEBUG = True
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = True
    rotate_tool_key()
    server = local_server(self_signed_cert("127.0.0.1"))
    for port, kind in ((server.port, "SSLError"), (1, "NewConnectionError")):
        site = f"https://127.0.0.1:{port}"
        registration = _make_registration(
            issuer=site, client_id=kind, auth_token_url=f"{site}/token", source=source
        )
        with pytest.raises(LTIAdvantageTokenError) as token_error:
            fetch_service_token(registration, [AGS_LINEITEM_SCOPE])
        with (
            mock.patch("engage.lti.advantage.fetch_service_token", return_value="tok"),
            pytest.raises(LTIAdvantageError) as error,
        ):
            _post_score(registration)
        for failure in (token_error.value, error.value):
            detail = _handle_advantage_exception(failure)[3]
            assert detail.endswith(f"request failed (transport, {kind}).")


@pytest.mark.django_db
def test_manual_platform_may_be_private_but_never_link_local(
    monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    """Staff typed these URLs, so a private LMS works; a metadata service is no LMS."""
    settings.DEBUG = False
    rotate_tool_key()
    registration = _make_registration()
    for address, dialled in (("10.0.0.5", True), ("169.254.169.254", False)):
        answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]
        monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, _answer=answer, **_kw: _answer)
        with (
            mock.patch("engage.http_guard._connection_pool") as pool,
            pytest.raises(LTIAdvantageTokenError) as error,
        ):
            pool.return_value.urlopen.side_effect = OSError("no network in this test")
            fetch_service_token(registration, [NRPS_SCOPE])
        assert error.value.code == "token_request_failed"
        assert bool(pool.call_count) is dialled
