"""Integration tests for engage.fake_sso OIDC and SAML 2.0 test harness."""

from __future__ import annotations

import base64
import hashlib
import html
import importlib
import importlib.util
import re
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, RequestFactory, override_settings
from django.urls import include, path
from lxml import etree

from engage.accounts.models import User
from engage.fake_sso.keys import (
    OIDC_CLIENT_ID,
    OIDC_CLIENT_SECRET,
    PERSONAS,
    ensure_oidc_key,
    ensure_saml_key_and_cert,
    fake_sso_dir,
)
from engage.fake_sso.management.commands.engage_seed_fake_sso import (
    Command as SeedFakeSsoCommand,
)
from engage.fake_sso.oidc_views import (
    oidc_discovery_view,
    oidc_jwks_view,
    oidc_token_view,
    oidc_userinfo_view,
)
from engage.identity.adapters.oidc import clear_oidc_caches
from engage.identity.models import LoginProvider, ProviderAccount, SAMLProviderConfig
from engage.lti.models import LTIRegistration
from local_server import RecordedRequest, StubResponse

urlpatterns = [
    path("fake_sso/", include("engage.fake_sso.urls", namespace="fake_sso")),
    path("auth/", include("engage.identity.urls")),
]

SETTINGS_PATH = Path(importlib.import_module("engage.project.settings").__file__ or "")
STRONG_SECRET = "fake-sso-gating-test-secret-0123456789abcdef"


@pytest.fixture(autouse=True)
def _isolated_fake_sso_state(tmp_path: Path, settings: Any) -> None:
    """Keep all generated keys, certs, and ephemeral OIDC state in pytest tmp_path."""
    settings.BASE_DIR = tmp_path
    clear_oidc_caches()


def _load_settings(monkeypatch: pytest.MonkeyPatch, *, debug: str, flag: str | None) -> Any:
    monkeypatch.setenv("DJANGO_DEBUG", debug)
    monkeypatch.setenv("DJANGO_SECRET_KEY", STRONG_SECRET)
    monkeypatch.setenv("DATABASE_URL", "postgresql://engage:engage@localhost:5432/engage")
    if flag is None:
        monkeypatch.delenv("ENGAGE_TEST_FAKE_SSO", raising=False)
    else:
        monkeypatch.setenv("ENGAGE_TEST_FAKE_SSO", flag)
    spec = importlib.util.spec_from_file_location("engage_sso_settings_probe", SETTINGS_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fake_sso_settings_gating(monkeypatch: pytest.MonkeyPatch) -> None:
    """ENGAGE_TEST_FAKE_SSO is refused without DEBUG and opt-in under DEBUG."""
    with pytest.raises(ImproperlyConfigured, match="ENGAGE_TEST_FAKE_SSO requires DJANGO_DEBUG=1"):
        _load_settings(monkeypatch, debug="0", flag="1")

    enabled = _load_settings(monkeypatch, debug="1", flag="1")
    assert enabled.ENABLE_FAKE_SSO is True
    assert "engage.fake_sso" in enabled.INSTALLED_APPS

    disabled = _load_settings(monkeypatch, debug="1", flag=None)
    assert disabled.ENABLE_FAKE_SSO is False
    assert "engage.fake_sso" not in disabled.INSTALLED_APPS


def test_fake_sso_keys_stored_only_under_base_dir(tmp_path: Path) -> None:
    """Ephemeral keys and certs are written strictly under BASE_DIR/fake_sso."""
    _, jwk = ensure_oidc_key()
    key_pem, cert_pem = ensure_saml_key_and_cert()

    assert jwk["kty"] == "RSA"
    assert jwk["alg"] == "RS256"
    assert "BEGIN PRIVATE KEY" in key_pem
    assert "BEGIN CERTIFICATE" in cert_pem

    sso_dir = fake_sso_dir()
    assert sso_dir == tmp_path / "fake_sso"
    assert (sso_dir / "oidc_rsa_private.pem").is_file()
    assert (sso_dir / "saml_idp_private.pem").is_file()
    assert (sso_dir / "saml_idp_cert.pem").is_file()


def _encode_deflate_authn_request(
    *,
    request_id: str = "_req_1",
    sp_entity_id: str = "http://testserver/auth/saml/metadata/1/",
    acs_url: str = "http://testserver/auth/saml/acs/1/",
) -> str:
    xml = (
        '<samlp:AuthnRequest xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" '
        'xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" '
        f'ID="{request_id}" Version="2.0" IssueInstant="2026-11-24T00:00:00Z" '
        f'AssertionConsumerServiceURL="{acs_url}">'
        f"<saml:Issuer>{sp_entity_id}</saml:Issuer>"
        "</samlp:AuthnRequest>"
    ).encode()
    compressor = zlib.compressobj(level=9, wbits=-15)
    return base64.b64encode(compressor.compress(xml) + compressor.flush()).decode("ascii")


@pytest.mark.django_db
@pytest.mark.urls(__name__)
def test_fake_sso_security_hygiene(client: Client) -> None:
    """Validate redirect_uri, ACS targets, HTML escaping, client credentials, and PKCE."""
    for bad_redirect in (
        "javascript:alert(1)",
        "//evil.example/cb",
        "https://user:pw@evil.example/cb",
        "http://evil.example/\ncb",
        "https://evil.example/cb\\path",
        "/cb#frag",
        "https://evil.example/cb",
    ):
        res = client.get(
            "/fake_sso/oidc/authorize",
            {
                "client_id": OIDC_CLIENT_ID,
                "redirect_uri": bad_redirect,
                "state": "s1",
                "nonce": "n1",
            },
        )
        assert res.status_code == 400

    # Omitted code_challenge_method defaults to "plain" per RFC 7636 and is refused (S256 required).
    plain_pkce_res = client.get(
        "/fake_sso/oidc/authorize",
        {
            "client_id": OIDC_CLIENT_ID,
            "redirect_uri": "http://testserver/cb",
            "state": "s-plain",
            "nonce": "n-plain",
            "code_challenge": "abc",
        },
    )
    assert plain_pkce_res.status_code == 302
    assert parse_qs(urlsplit(plain_pkce_res["Location"]).query)["error"] == ["invalid_request"]

    xss_state = '"><script>alert(1)</script>'
    picker = client.get(
        "/fake_sso/oidc/authorize",
        {
            "client_id": OIDC_CLIENT_ID,
            "redirect_uri": "http://testserver/cb",
            "state": xss_state,
            "nonce": "n-xss",
            "code_challenge": "abc",
            "code_challenge_method": "S256",
        },
    )
    assert picker.status_code == 200
    assert b"<script>alert(1)</script>" not in picker.content
    assert b"&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in picker.content

    verifier = "pkce-verifier-value-with-enough-entropy-0123456789"
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .decode("ascii")
        .rstrip("=")
    )
    auth_res = client.post(
        "/fake_sso/oidc/authorize",
        {
            "client_id": OIDC_CLIENT_ID,
            "redirect_uri": "http://testserver/cb",
            "state": "st-pkce",
            "nonce": "n-pkce",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "user": "student",
        },
    )
    assert auth_res.status_code == 302
    code = parse_qs(urlsplit(auth_res["Location"]).query)["code"][0]

    bad_secret = client.post(
        "/fake_sso/oidc/token",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "http://testserver/cb",
            "client_id": OIDC_CLIENT_ID,
            "client_secret": "wrong-secret",
            "code_verifier": verifier,
        },
    )
    assert bad_secret.status_code == 401

    bad_pkce = client.post(
        "/fake_sso/oidc/token",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "http://testserver/cb",
            "client_id": OIDC_CLIENT_ID,
            "client_secret": OIDC_CLIENT_SECRET,
            "code_verifier": "wrong-verifier",
        },
    )
    assert bad_pkce.status_code == 400

    # Non-ASCII code_verifier returns HTTP 400 (never 500).
    auth_res_nonascii = client.post(
        "/fake_sso/oidc/authorize",
        {
            "client_id": OIDC_CLIENT_ID,
            "redirect_uri": "http://testserver/cb",
            "state": "st-nonascii",
            "nonce": "n-nonascii",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "user": "student",
        },
    )
    code_nonascii = parse_qs(urlsplit(auth_res_nonascii["Location"]).query)["code"][0]
    nonascii_pkce = client.post(
        "/fake_sso/oidc/token",
        {
            "grant_type": "authorization_code",
            "code": code_nonascii,
            "redirect_uri": "http://testserver/cb",
            "client_id": OIDC_CLIENT_ID,
            "client_secret": OIDC_CLIENT_SECRET,
            "code_verifier": "verifier-ünicode-µ",
        },
    )
    assert nonascii_pkce.status_code == 400

    # Consumed code from failed PKCE attempt cannot be replayed; get fresh code for replay check.
    auth_res2 = client.post(
        "/fake_sso/oidc/authorize",
        {
            "client_id": OIDC_CLIENT_ID,
            "redirect_uri": "http://testserver/cb",
            "state": "st-pkce-2",
            "nonce": "n-pkce-2",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "user": "student",
        },
    )
    code2 = parse_qs(urlsplit(auth_res2["Location"]).query)["code"][0]
    ok_token = client.post(
        "/fake_sso/oidc/token",
        {
            "grant_type": "authorization_code",
            "code": code2,
            "redirect_uri": "http://testserver/cb",
            "client_id": OIDC_CLIENT_ID,
            "client_secret": OIDC_CLIENT_SECRET,
            "code_verifier": verifier,
        },
    )
    assert ok_token.status_code == 200
    reused = client.post(
        "/fake_sso/oidc/token",
        {
            "grant_type": "authorization_code",
            "code": code2,
            "redirect_uri": "http://testserver/cb",
            "client_id": OIDC_CLIENT_ID,
            "client_secret": OIDC_CLIENT_SECRET,
            "code_verifier": verifier,
        },
    )
    assert reused.status_code == 400

    # SAML ACS validation rejects external / non-matching hosts, malformed zlib, and escapes XSS.
    malformed_zlib = base64.b64encode(b"not-valid-raw-deflate-stream").decode("ascii")
    assert (
        client.get(
            "/fake_sso/saml/sso", {"SAMLRequest": malformed_zlib, "RelayState": "rs1"}
        ).status_code
        == 400
    )

    bad_saml = _encode_deflate_authn_request(acs_url="https://evil.example/auth/saml/acs/1/")
    assert (
        client.get("/fake_sso/saml/sso", {"SAMLRequest": bad_saml, "RelayState": "rs1"}).status_code
        == 400
    )

    ipv6_saml = _encode_deflate_authn_request(acs_url="http://[::1]:8000/auth/saml/acs/1/")
    with override_settings(ALLOWED_HOSTS=["[::1]", "[::2]", "testserver"]):
        assert (
            client.get(
                "/fake_sso/saml/sso",
                {"SAMLRequest": ipv6_saml, "RelayState": "rs1"},
                HTTP_HOST="[::1]:8000",
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/fake_sso/saml/sso",
                {"SAMLRequest": ipv6_saml, "RelayState": "rs1"},
                HTTP_HOST="[::2]:8000",
            ).status_code
            == 400
        )

    good_saml = _encode_deflate_authn_request(acs_url="http://testserver/auth/saml/acs/1/")
    saml_picker = client.get(
        "/fake_sso/saml/sso",
        {"SAMLRequest": good_saml, "RelayState": xss_state},
    )
    assert saml_picker.status_code == 200
    assert b"<script>alert(1)</script>" not in saml_picker.content
    assert b"&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in saml_picker.content


@pytest.mark.django_db
@pytest.mark.urls(__name__)
def test_oidc_end_to_end_via_loopback_http_guard(
    client: Client,
    local_server: Any,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise /auth/login -> /fake_sso/oidc -> /auth/callback over real loopback HTTP."""
    factory = RequestFactory()
    server = local_server()

    def respond(req: RecordedRequest) -> StubResponse:
        host = f"127.0.0.1:{server.port}"
        if req.path == "/fake_sso/oidc/.well-known/openid-configuration":
            django_req = factory.get(req.path, HTTP_HOST=host)
            res = oidc_discovery_view(django_req)
        elif req.path == "/fake_sso/oidc/jwks.json":
            django_req = factory.get(req.path, HTTP_HOST=host)
            res = oidc_jwks_view(django_req)
        elif req.path == "/fake_sso/oidc/token":
            post_data = {k: v[0] for k, v in parse_qs(req.body.decode("utf-8")).items()}
            headers: dict[str, str] = {"HTTP_HOST": host}
            if "authorization" in req.headers:
                headers["HTTP_AUTHORIZATION"] = req.headers["authorization"]
            django_req = factory.post(req.path, data=post_data, **headers)
            res = oidc_token_view(django_req)
        elif req.path == "/fake_sso/oidc/userinfo":
            headers = {"HTTP_HOST": host}
            if "authorization" in req.headers:
                headers["HTTP_AUTHORIZATION"] = req.headers["authorization"]
            django_req = factory.get(req.path, **headers)
            res = oidc_userinfo_view(django_req)
        else:
            return StubResponse(404, b"not found")
        return StubResponse(
            status=res.status_code,
            body=res.content,
            headers={"Content-Type": res["Content-Type"]},
        )

    server.responder = respond
    base = f"http://127.0.0.1:{server.port}"
    monkeypatch.setenv("FAKE_SSO_OIDC_SECRET", OIDC_CLIENT_SECRET)
    settings.DEBUG = True
    settings.ENABLE_FAKE_SSO = True

    call_command(SeedFakeSsoCommand(), base_url=base, backend_url=base)
    oidc_provider = LoginProvider.objects.get(kind="oidc", name="Campus OIDC")

    # Without ENGAGE_DR_ALLOW_PRIVATE_HOSTS=1, guarded_request refuses loopback discovery.
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = False
    refused = client.get(f"/auth/login/{oidc_provider.id}/?next=/events")
    assert refused.status_code == 400

    # With ENGAGE_DR_ALLOW_PRIVATE_HOSTS=1, discovery, authorize, token, JWKS, and userinfo pass.
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = True
    init_res = client.get(f"/auth/login/{oidc_provider.id}/?next=/events")
    assert init_res.status_code == 302
    auth_parts = urlsplit(init_res["Location"])
    assert auth_parts.path == "/fake_sso/oidc/authorize"

    picker_res = client.get(f"{auth_parts.path}?{auth_parts.query}")
    assert picker_res.status_code == 200
    assert b"Campus Student" in picker_res.content
    assert b"Campus Faculty" in picker_res.content

    query_params = {k: v[0] for k, v in parse_qs(auth_parts.query).items()}
    post_res = client.post(
        auth_parts.path,
        {**query_params, "user": "student"},
    )
    assert post_res.status_code == 302
    cb_parts = urlsplit(post_res["Location"])
    assert cb_parts.path == f"/auth/callback/{oidc_provider.id}/"

    cb_res = client.get(f"{cb_parts.path}?{cb_parts.query}")
    assert cb_res.status_code == 302
    assert cb_res["Location"] == "/events"

    account = ProviderAccount.objects.get(
        provider=oidc_provider,
        external_user_id=PERSONAS["student"]["sub"],
    )
    assert account.user.email == PERSONAS["student"]["email"]
    assert account.user.display_name == PERSONAS["student"]["name"]
    assert account.username == PERSONAS["student"]["username"]
    assert any(r.path == "/fake_sso/oidc/token" for r in server.requests)
    assert any(r.path == "/fake_sso/oidc/jwks.json" for r in server.requests)


@pytest.mark.django_db
@pytest.mark.urls(__name__)
def test_saml_end_to_end_two_hop_and_acs_verification(client: Client, settings: Any) -> None:
    """Exercise /auth/login -> /fake_sso/saml/sso -> /auth/saml/acs -> /auth/saml/complete."""
    settings.DEBUG = True
    settings.ENABLE_FAKE_SSO = True
    settings.ENGAGE_PUBLIC_BASE_URL = "http://testserver"

    call_command(
        SeedFakeSsoCommand(), base_url="http://testserver", backend_url="http://testserver"
    )
    saml_provider = LoginProvider.objects.get(kind="saml", name="Campus SAML")

    init_res = client.get(f"/auth/login/{saml_provider.id}/?next=/clubs")
    assert init_res.status_code == 302
    sso_parts = urlsplit(init_res["Location"])
    assert sso_parts.path == "/fake_sso/saml/sso"

    picker = client.get(f"{sso_parts.path}?{sso_parts.query}")
    assert picker.status_code == 200
    assert b"Campus Student" in picker.content
    assert b"Campus Faculty" in picker.content

    sso_params = {k: v[0] for k, v in parse_qs(sso_parts.query).items()}
    post_res = client.post(
        sso_parts.path,
        {
            "SAMLRequest": sso_params["SAMLRequest"],
            "RelayState": sso_params["RelayState"],
            "user": "faculty",
        },
    )
    assert post_res.status_code == 200

    doc = etree.HTML(post_res.content)
    form = doc.xpath("//form[@id='saml-response-form']")[0]
    action = form.get("action")
    assert action == f"http://testserver/auth/saml/acs/{saml_provider.id}/"
    saml_response = form.xpath(".//input[@name='SAMLResponse']")[0].get("value")
    relay_state = html.unescape(form.xpath(".//input[@name='RelayState']")[0].get("value"))

    acs_res = client.post(
        f"/auth/saml/acs/{saml_provider.id}/",
        {"SAMLResponse": saml_response, "RelayState": relay_state},
    )
    assert acs_res.status_code == 303
    complete_url = acs_res["Location"]
    assert re.match(r"^/auth/saml/complete/[^/]+/$", complete_url)

    complete_res = client.get(complete_url)
    assert complete_res.status_code == 302
    assert complete_res["Location"] == "/clubs"

    account = ProviderAccount.objects.get(
        provider=saml_provider,
        external_user_id=PERSONAS["faculty"]["sub"],
    )
    assert account.user.email == PERSONAS["faculty"]["email"]
    assert account.user.display_name == PERSONAS["faculty"]["name"]
    assert account.username == PERSONAS["faculty"]["username"]
    assert User.objects.filter(email=PERSONAS["faculty"]["email"]).exists()


@pytest.mark.django_db
def test_engage_seed_fake_sso_command_gating_and_lti_linking(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """engage_seed_fake_sso requires ENABLE_FAKE_SSO=1 and can link/unlink demo LTI."""
    settings.DEBUG = True
    settings.ENABLE_FAKE_SSO = False
    with pytest.raises(CommandError, match="ENGAGE_TEST_FAKE_SSO=1"):
        call_command(SeedFakeSsoCommand())

    settings.ENABLE_FAKE_SSO = True
    monkeypatch.delenv("FAKE_SSO_OIDC_SECRET", raising=False)

    reg = LTIRegistration.objects.create(
        issuer="http://localhost:5173/fake_lms",
        client_id="engage-demo-lti",
        auth_login_url="http://localhost:5173/fake_lms/auth/login/",
        auth_token_url="https://lms.demo.invalid/token",
        platform_jwks_url="http://localhost:5173/fake_lms/jwks/",
        enabled=True,
    )

    call_command(
        SeedFakeSsoCommand(),
        base_url="http://localhost:5173",
        backend_url="http://127.0.0.1:8002",
        link_lti_provider="saml",
    )

    oidc = LoginProvider.objects.get(kind="oidc", name="Campus OIDC")
    saml = LoginProvider.objects.get(kind="saml", name="Campus SAML")
    saml_cfg = SAMLProviderConfig.objects.get(provider=saml)
    assert oidc.issuer == "http://127.0.0.1:8002/fake_sso/oidc"
    assert saml_cfg.idp_sso_url == "http://localhost:5173/fake_sso/saml/sso"
    assert "BEGIN CERTIFICATE" in saml_cfg.idp_x509_cert_pem

    reg.refresh_from_db()
    assert reg.login_provider == saml

    call_command(SeedFakeSsoCommand(), link_lti_provider="unlink")
    reg.refresh_from_db()
    assert reg.login_provider is None
