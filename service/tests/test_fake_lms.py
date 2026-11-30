"""Tests for the test-only LTI platform: gating, signing, verification and the seed wiring."""

from __future__ import annotations

import base64
import importlib
import importlib.util
import json
import re
import time
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings as django_settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.test import Client, override_settings
from django.urls import Resolver404, include, path, resolve
from django.utils import timezone

from engage.accounts.management.commands.engage_seed_demo import (
    DEMO_COURSE_KEY,
    DEMO_LMS_URL,
)
from engage.accounts.models import User
from engage.fake_lms import signing, views
from engage.fake_lms.signing import (
    CLIENT_ID,
    CONTENT_ITEMS_CLAIM,
    COURSE_KEY,
    DATA_CLAIM,
    DEPLOYMENT_CLAIM,
    DEPLOYMENT_ID,
    EXT_CLAIM,
    KEY_ID,
    MESSAGE_TYPE_CLAIM,
    PERSONAS,
    UNMIRRORED_COURSE_KEY,
    LaunchSpec,
    build_id_token,
    platform_jwks,
    verify_deep_link_response,
)
from engage.fake_oauth.views import USER_PROFILES
from engage.lti.models import LTIIdentity, LTIRegistration, OIDCLoginAttempt

urlpatterns = [
    path("fake_lms/", include("engage.fake_lms.urls", namespace="fake_lms")),
    path("lti/", include("engage.lti.urls")),
]

SETTINGS_PATH = Path(importlib.import_module("engage.project.settings").__file__)
STRONG_SECRET = "fake-lms-gating-test-secret-0123456789abcdef"
ISSUER = "http://testserver/fake_lms"
TARGET = "http://testserver/lti/launch/"


def _load_settings(monkeypatch: pytest.MonkeyPatch, *, debug: str, flag: str | None) -> Any:
    """Execute the settings module with a given environment, as a fresh module object.

    Django keeps the settings it loaded at startup, so the probe does not change the test run.

    Args:
        monkeypatch: Pytest fixture that restores the environment after the test.
        debug: Value for DJANGO_DEBUG.
        flag: Value for ENGAGE_TEST_FAKE_LMS, or None to leave it unset.

    Returns:
        The executed settings module.
    """
    monkeypatch.setenv("DJANGO_DEBUG", debug)
    monkeypatch.setenv("DJANGO_SECRET_KEY", STRONG_SECRET)
    monkeypatch.setenv("DATABASE_URL", "postgresql://engage:engage@localhost:5432/engage")
    if flag is None:
        monkeypatch.delenv("ENGAGE_TEST_FAKE_LMS", raising=False)
    else:
        monkeypatch.setenv("ENGAGE_TEST_FAKE_LMS", flag)
    spec = importlib.util.spec_from_file_location("engage_settings_probe", SETTINGS_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fake_lms_is_refused_without_debug(monkeypatch: pytest.MonkeyPatch) -> None:
    """ENGAGE_TEST_FAKE_LMS without DJANGO_DEBUG stops startup instead of signing tokens."""
    with pytest.raises(ImproperlyConfigured, match="ENGAGE_TEST_FAKE_LMS requires DJANGO_DEBUG=1"):
        _load_settings(monkeypatch, debug="0", flag="1")


def test_fake_lms_is_installed_only_with_flag_and_debug(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app and its flag are enabled together, and only when both conditions hold."""
    module = _load_settings(monkeypatch, debug="1", flag="1")
    assert module.ENABLE_FAKE_LMS is True
    assert "engage.fake_lms" in module.INSTALLED_APPS


@pytest.mark.parametrize("flag", [None, "0"])
def test_fake_lms_stays_off_without_the_flag(
    monkeypatch: pytest.MonkeyPatch, flag: str | None
) -> None:
    """Without the flag the app is absent, even in DEBUG, and production settings load."""
    debug_module = _load_settings(monkeypatch, debug="1", flag=flag)
    assert debug_module.ENABLE_FAKE_LMS is False
    assert "engage.fake_lms" not in debug_module.INSTALLED_APPS

    production_module = _load_settings(monkeypatch, debug="0", flag=flag)
    assert production_module.ENABLE_FAKE_LMS is False


def test_fake_lms_routes_are_not_served_by_default() -> None:
    """With the flag unset, the fake platform paths fall through to the SPA, not the platform."""
    assert django_settings.ENABLE_FAKE_LMS is False
    with pytest.raises(Resolver404):
        resolve("/fake_lms/jwks/")


def test_fake_lms_constants_match_the_seeded_registration() -> None:
    """The platform and the demo seed must agree on the registration and the course."""
    assert CLIENT_ID == "engage-demo-lti"
    assert DEPLOYMENT_ID == "demo-deployment"
    assert COURSE_KEY == DEMO_COURSE_KEY
    assert DEMO_LMS_URL == "https://lms.demo.invalid"


def _launch_claims(spec: LaunchSpec, nonce: str = "nonce-1") -> dict[str, Any]:
    """Decode a freshly built id_token with the platform's own public key.

    Args:
        spec: The launch to sign.
        nonce: Nonce to embed.

    Returns:
        The verified claims.
    """
    token = build_id_token(spec, nonce=nonce, return_url=f"{ISSUER}/deep-link/return/", data="d1")
    key = jwt.PyJWK(platform_jwks()["keys"][0]).key
    return jwt.decode(token, key, algorithms=["RS256"], audience=CLIENT_ID)


def test_id_token_for_a_resource_launch_carries_the_lti_claims() -> None:
    """A resource launch names the learner, the course, the target and the custom target."""
    spec = LaunchSpec(
        issuer=ISSUER,
        target=TARGET,
        persona="learner",
        kind="resource",
        engage_target="org:1c2d3e4f-5a6b-4c7d-8e9f-0a1b2c3d4e5f",
    )
    claims = _launch_claims(spec)
    assert claims["iss"] == ISSUER
    assert claims["sub"] == "1"
    assert claims["nonce"] == "nonce-1"
    assert claims[MESSAGE_TYPE_CLAIM] == "LtiResourceLinkRequest"
    assert claims["https://purl.imsglobal.org/spec/lti/claim/target_link_uri"] == TARGET
    assert claims["https://purl.imsglobal.org/spec/lti/claim/context"]["id"] == COURSE_KEY
    assert claims["https://purl.imsglobal.org/spec/lti/claim/custom"] == {
        "engage_target": "org:1c2d3e4f-5a6b-4c7d-8e9f-0a1b2c3d4e5f"
    }


@pytest.mark.parametrize("persona", ["learner", "instructor"])
def test_each_persona_sends_the_username_of_its_fake_oauth_account(persona: str) -> None:
    """Engage binds launches on the ext username, so it must name the account the persona uses."""
    spec = LaunchSpec(issuer=ISSUER, target=TARGET, persona=persona, kind="resource")
    claims = _launch_claims(spec)
    username = claims[EXT_CLAIM]["user_username"]
    assert username == PERSONAS[persona].username
    assert USER_PROFILES[username]["id"] == int(claims["sub"])


def test_id_token_for_a_deep_linking_request_asks_for_the_picker_options() -> None:
    """A deep linking request names the return endpoint, the echoed data and accepts a window."""
    spec = LaunchSpec(
        issuer=ISSUER,
        target=TARGET,
        persona="instructor",
        kind="deep_linking",
        accept_multiple=True,
    )
    claims = _launch_claims(spec)
    settings_claim = claims["https://purl.imsglobal.org/spec/lti-dl/claim/deep_linking_settings"]
    assert claims[MESSAGE_TYPE_CLAIM] == "LtiDeepLinkingRequest"
    assert settings_claim["deep_link_return_url"] == f"{ISSUER}/deep-link/return/"
    assert settings_claim["accept_types"] == ["ltiResourceLink"]
    assert settings_claim["accept_presentation_document_targets"] == ["window"]
    assert settings_claim["accept_multiple"] is True
    assert settings_claim["data"] == "d1"


def test_launch_hint_round_trips_and_rejects_bad_input() -> None:
    """The hint carries the launch settings, and anything malformed is refused."""
    spec = LaunchSpec(issuer=ISSUER, target=TARGET, persona="learner", kind="resource")
    assert LaunchSpec.from_hint(spec.to_hint()) == spec

    with pytest.raises(ValueError, match="malformed"):
        LaunchSpec.from_hint("not json at all")
    unknown = base64.urlsafe_b64encode(
        json.dumps(
            {"issuer": ISSUER, "target": TARGET, "persona": "root", "kind": "resource"}
        ).encode()
    ).decode()
    with pytest.raises(ValueError, match="unknown persona or kind"):
        LaunchSpec.from_hint(unknown)


def _engage_response(
    *,
    aud: str = ISSUER,
    iss: str = CLIENT_ID,
    data: str | None = "state-1",
    message_type: str = "LtiDeepLinkingResponse",
    deployment: str = DEPLOYMENT_ID,
    items: Any = None,
    key: rsa.RSAPrivateKey | None = None,
    kid: str = KEY_ID,
) -> str:
    """Build a Deep Linking response the way Engage signs one, for the verifier tests.

    Args:
        aud: Audience claim.
        iss: Issuer claim, which is the tool's client id.
        data: Echoed data claim, or None to omit it.
        message_type: Message type claim.
        deployment: Deployment id claim.
        items: Content items; a single ltiResourceLink item when None.
        key: Private key to sign with; the platform's own key when None.
        kid: Key id in the header.

    Returns:
        A signed JWT string.
    """
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": iss,
        "aud": aud,
        "iat": now,
        "exp": now + 300,
        "nonce": "response-nonce",
        DEPLOYMENT_CLAIM: deployment,
        MESSAGE_TYPE_CLAIM: message_type,
        CONTENT_ITEMS_CLAIM: items
        if items is not None
        else [
            {
                "type": "ltiResourceLink",
                "title": "Robotics Society",
                "url": "http://testserver/lti/launch/",
                "custom": {"engage_target": "org:1c2d3e4f-5a6b-4c7d-8e9f-0a1b2c3d4e5f"},
            }
        ],
    }
    if data is not None:
        claims[DATA_CLAIM] = data
    signing_key = key if key is not None else signing._platform_key()
    return jwt.encode(claims, signing_key, algorithm="RS256", headers={"kid": kid})


def test_verifier_accepts_a_matching_deep_linking_response() -> None:
    """A response with the right audience, issuer, deployment, data and items verifies."""
    claims = verify_deep_link_response(
        _engage_response(), jwks=platform_jwks(), issuer=ISSUER, state="state-1"
    )
    assert claims[CONTENT_ITEMS_CLAIM][0]["title"] == "Robotics Society"


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"state": "other"}, "echo the data"),
        ({"iss": "some-other-client"}, "signature or claims are invalid"),
        ({"data": None}, "echo the data"),
        ({"message_type": "LtiResourceLinkRequest"}, "not a Deep Linking response"),
        ({"deployment": "another-deployment"}, "another deployment"),
        ({"items": "not-a-list"}, "content_items"),
        ({"kid": "unknown-kid"}, "No Engage key"),
    ],
)
def test_verifier_rejects_responses_that_do_not_match(
    overrides: dict[str, Any], reason: str
) -> None:
    """Each mismatch in a Deep Linking response is reported, not accepted."""
    state = overrides.pop("state", "state-1")
    kwargs: dict[str, Any] = {"aud": ISSUER, "data": "state-1", **overrides}
    token = _engage_response(**kwargs)
    with pytest.raises(ValueError, match=reason):
        verify_deep_link_response(token, jwks=platform_jwks(), issuer=ISSUER, state=state)


def test_verifier_rejects_a_response_signed_by_another_key() -> None:
    """A response signed with a key that the JWKS does not publish fails the signature check."""
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = _engage_response(key=other)
    with pytest.raises(ValueError, match="signature or claims are invalid"):
        verify_deep_link_response(token, jwks=platform_jwks(), issuer=ISSUER, state="state-1")


@override_settings(ROOT_URLCONF=__name__)
def test_launch_redirects_to_engage_login_with_the_launch_hint(client: Client) -> None:
    """A launch starts an OIDC login at Engage, naming the issuer, client and hint."""
    response = client.get(
        "/fake_lms/launch/",
        {"persona": "instructor", "kind": "deep_linking", "accept_multiple": "1"},
    )
    assert response.status_code == 302
    location = response["Location"]
    assert location.startswith("/lti/login/?")
    query = parse_qs(urlsplit(location).query)
    assert query["iss"] == [ISSUER]
    assert query["client_id"] == [CLIENT_ID]
    assert query["target_link_uri"] == [TARGET]
    spec = LaunchSpec.from_hint(query["lti_message_hint"][0])
    assert (spec.persona, spec.kind, spec.accept_multiple) == ("instructor", "deep_linking", True)


@override_settings(ROOT_URLCONF=__name__)
def test_launch_refuses_unknown_personas(client: Client) -> None:
    """An unknown persona or kind is a bad request, not a launch."""
    assert (
        client.get("/fake_lms/launch/", {"persona": "root", "kind": "resource"}).status_code == 400
    )


@override_settings(ROOT_URLCONF=__name__)
def test_launch_can_target_the_unmirrored_course(client: Client) -> None:
    """The unmirrored course is launchable, so Engage can show its plain directory."""
    response = client.get(
        "/fake_lms/launch/",
        {"persona": "learner", "kind": "resource", "course": UNMIRRORED_COURSE_KEY},
    )
    query = parse_qs(urlsplit(response["Location"]).query)
    spec = LaunchSpec.from_hint(query["lti_message_hint"][0])
    assert spec.course_key == UNMIRRORED_COURSE_KEY


@override_settings(ROOT_URLCONF=__name__, DEBUG=True)
def test_launch_carries_optional_return_url_in_debug_id_token(client: Client) -> None:
    """Optional return_url on /fake_lms/launch/ sets launch_presentation.return_url under DEBUG."""
    response = client.get(
        "/fake_lms/launch/",
        {
            "persona": "learner",
            "kind": "resource",
            "return_url": "http://localhost:5173/fake_lms/",
        },
    )
    query = parse_qs(urlsplit(response["Location"]).query)
    spec = LaunchSpec.from_hint(query["lti_message_hint"][0])
    assert spec.return_url == "http://localhost:5173/fake_lms/"
    claims = _launch_claims(spec)
    assert claims["https://purl.imsglobal.org/spec/lti/claim/launch_presentation"] == {
        "document_target": "window",
        "return_url": "http://localhost:5173/fake_lms/",
    }

    with override_settings(DEBUG=False):
        prod_resp = client.get(
            "/fake_lms/launch/",
            {
                "persona": "learner",
                "kind": "resource",
                "return_url": "http://localhost:5173/fake_lms/",
            },
        )
    prod_query = parse_qs(urlsplit(prod_resp["Location"]).query)
    assert LaunchSpec.from_hint(prod_query["lti_message_hint"][0]).return_url == ""


@override_settings(ROOT_URLCONF=__name__)
def test_authorize_posts_a_signed_id_token_to_the_launch_url(client: Client) -> None:
    """The authorization response posts a signed id_token with the nonce and state echoed."""
    spec = LaunchSpec(issuer=ISSUER, target=TARGET, persona="learner", kind="resource")
    response = client.get(
        "/fake_lms/auth/login/",
        {
            "client_id": CLIENT_ID,
            "response_type": "id_token",
            "response_mode": "form_post",
            "scope": "openid",
            "redirect_uri": TARGET,
            "nonce": "nonce-1",
            "state": "state-1",
            "login_hint": "learner",
            "lti_message_hint": spec.to_hint(),
        },
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert f'action="{TARGET}"' in html
    assert 'name="state" value="state-1"' in html
    token = re.search(r'name="id_token" value="([^"]+)"', html)
    assert token is not None
    claims = jwt.decode(
        token.group(1),
        jwt.PyJWK(platform_jwks()["keys"][0]).key,
        algorithms=["RS256"],
        audience=CLIENT_ID,
    )
    assert claims["nonce"] == "nonce-1"
    assert claims[MESSAGE_TYPE_CLAIM] == "LtiResourceLinkRequest"


@override_settings(ROOT_URLCONF=__name__)
def test_authorize_refuses_a_request_that_does_not_match_the_launch(client: Client) -> None:
    """A different client id than the launch's registration gets no id_token."""
    spec = LaunchSpec(issuer=ISSUER, target=TARGET, persona="learner", kind="resource")
    response = client.get(
        "/fake_lms/auth/login/",
        {
            "client_id": "someone-else",
            "response_type": "id_token",
            "response_mode": "form_post",
            "redirect_uri": TARGET,
            "nonce": "n",
            "state": "s",
            "lti_message_hint": spec.to_hint(),
        },
    )
    assert response.status_code == 400
    assert b"id_token" not in response.content


@override_settings(ROOT_URLCONF=__name__)
def test_jwks_publishes_the_public_key_only(client: Client) -> None:
    """The JWKS names the platform key by kid and carries no private parameters."""
    response = client.get("/fake_lms/jwks/")
    key = response.json()["keys"][0]
    assert key["kid"] == KEY_ID
    assert key["kty"] == "RSA"
    assert "d" not in key and "p" not in key and "q" not in key


@override_settings(ROOT_URLCONF=__name__)
def test_return_endpoint_verifies_the_response_against_engage_jwks(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The return page shows the content items only after the signature and echo check pass."""
    monkeypatch.setattr(views, "_fetch_engage_jwks", lambda _request: platform_jwks())
    token = _engage_response(data="state-9")

    response = client.post("/fake_lms/deep-link/return/?state=state-9", {"JWT": token})
    assert response.status_code == 200
    body = response.content.decode()
    assert "Verified deep linking response" in body
    assert "org:1c2d3e4f-5a6b-4c7d-8e9f-0a1b2c3d4e5f" in body

    stale = client.post("/fake_lms/deep-link/return/?state=other", {"JWT": token})
    assert stale.status_code == 400
    assert "Verification failed" in stale.content.decode()


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_seed_points_the_registration_at_the_fake_platform() -> None:
    """With the fake platform enabled, the seed registers its URLs and keys, and reverts cleanly."""
    with override_settings(ENABLE_FAKE_LMS=True):
        call_command("engage_seed_demo", flush=True)
        registration = LTIRegistration.objects.get(client_id="engage-demo-lti")
        assert registration.issuer == "http://localhost:5173/fake_lms"
        assert registration.auth_login_url == "http://localhost:5173/fake_lms/auth/login/"
        assert registration.jwks_url == "http://127.0.0.1:8000/fake_lms/jwks/"

    # A real launch leaves identity and attempt rows that reference the registration and the user.
    # A flush in the other mode must still remove the fake registration, and must not be blocked.
    registration = LTIRegistration.objects.get(issuer="http://localhost:5173/fake_lms")
    LTIIdentity.objects.create(
        registration=registration, subject="1", user=User.objects.get(email="learner@campus.edu")
    )
    OIDCLoginAttempt.objects.create(
        registration=registration,
        state_hash="a" * 64,
        nonce_hash="b" * 64,
        browser_binding_hash="c" * 64,
        expected_target="http://localhost:5173/lti/launch/",
        expires_at=timezone.now() + timedelta(minutes=5),
    )

    # Flushing in the other mode removes the fake registration as well as the demo one.
    call_command("engage_seed_demo", flush=True)
    assert LTIRegistration.objects.get(client_id="engage-demo-lti").issuer == DEMO_LMS_URL
    assert not LTIRegistration.objects.filter(issuer="http://localhost:5173/fake_lms").exists()
