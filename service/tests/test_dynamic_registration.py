"""LTI Advantage Dynamic Registration, tool side: invites, registration, the page, and approval."""

from __future__ import annotations

import copy
import json
import logging
import re
import socket
import threading
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from dr_support import PLATFORM_CLAIM, TOOL_CLAIM, FakePlatform, fixture
from engage import http_guard
from engage.accounts.models import User
from engage.http_guard import (
    REASON_ENCODING,
    REASON_HOST_REFUSED,
    REASON_REDIRECT,
    REASON_TOO_LARGE,
    REASON_TRANSPORT,
    REASON_UNRESOLVABLE,
    REASON_URL,
    GuardError,
)
from engage.identity.models import LoginProvider
from engage.lti.models import LTIDeployment, LTIIdentity, LTIRegistration, RegistrationInvite
from engage.lti.registration import (
    CONFIG_MAX_BYTES,
    ERROR_CATALOG,
    LTI_ADVANTAGE_DESIRED_SCOPES,
    REGISTRATION_RESPONSE_MAX_BYTES,
    RegistrationError,
    build_registration_request,
    register_platform,
    validate_platform_configuration,
)
from engage.lti.services import (
    INVITE_TTL,
    PublicUrlNotConfiguredError,
    _digest,
    approve_registration,
    create_registration_invite,
    find_valid_invite,
    public_base_url,
    registration_invite_url,
    same_issuer_registrations,
)
from local_server import RecordedRequest, StubResponse

PUBLIC = "https://engage.example.edu"
REG_TOKEN = "REGTOKEN-3f9a1c0b7d"
ACCESS_TOKEN = "RAT-SECRET-8d21e4"


@pytest.fixture(autouse=True)
def public_settings(settings: Any) -> None:
    """Give every test a public URL, production-like DEBUG, and the SSRF override off."""
    settings.ENGAGE_PUBLIC_BASE_URL = PUBLIC
    settings.DEBUG = False
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = False


@pytest.fixture(autouse=True)
def public_endpoint_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve every platform endpoint host to a public address without touching DNS."""
    monkeypatch.setattr(
        "engage.lti.registration.resolve_pinned", lambda host, port: ["93.184.216.34"]
    )


@pytest.fixture
def staff(db: None) -> User:
    """Return a staff user who mints invites."""
    return User.objects.create_user(email="staff@campus.edu", is_staff=True)


@pytest.fixture
def invite(staff: User) -> tuple[RegistrationInvite, str]:
    """Return a fresh invite and its plaintext token."""
    return create_registration_invite(staff, note="Moodle production")


@pytest.fixture
def token(invite: tuple[RegistrationInvite, str]) -> str:
    """Return the plaintext token of the fresh invite."""
    return invite[1]


@pytest.fixture
def moodle(monkeypatch: pytest.MonkeyPatch) -> FakePlatform:
    """Stub the network with a Moodle-shaped platform."""
    fake = FakePlatform(fixture("moodle"))
    monkeypatch.setattr("engage.lti.registration.guarded_request", fake)
    return fake


@pytest.fixture
def canvas(monkeypatch: pytest.MonkeyPatch) -> FakePlatform:
    """Stub the network with a Canvas-shaped platform."""
    fake = FakePlatform(fixture("canvas"))
    monkeypatch.setattr("engage.lti.registration.guarded_request", fake)
    return fake


def go(
    platform: FakePlatform, invite_token: str, registration_token: str = REG_TOKEN
) -> LTIRegistration:
    """Run register_platform against the stub platform's own configuration URL."""
    return register_platform(invite_token, platform.fixture.config_url, registration_token)


def code_of(platform: FakePlatform, invite_token: str, **kwargs: str) -> str:
    """Run a registration that must fail and return its stable error code."""
    with pytest.raises(RegistrationError) as error:
        go(platform, invite_token, **kwargs)
    return error.value.code


def assert_nothing_registered_and_invite_reusable(invite_token: str) -> None:
    """A failed attempt creates nothing and leaves the invite usable for a retry."""
    assert LTIRegistration.objects.count() == 0
    assert LTIDeployment.objects.count() == 0
    assert find_valid_invite(invite_token) is not None


# ---------------------------------------------------------------------------------------------
# Invites
# ---------------------------------------------------------------------------------------------


def test_invite_stores_only_the_token_digest(staff: User) -> None:
    """The plaintext token is returned once and only its SHA-256 digest is stored."""
    invite, token = create_registration_invite(staff, note="Moodle production")

    stored = RegistrationInvite.objects.get(pk=invite.pk)
    assert stored.token_hash == _digest(token)
    assert re.fullmatch(r"[0-9a-f]{64}", stored.token_hash)
    for field in stored._meta.fields:
        assert token not in str(getattr(stored, field.name)), field.name
    assert len(token) >= 43  # 256 bits, urlsafe-base64


def test_invite_tokens_are_unique_and_expire_in_24_hours(staff: User) -> None:
    """Each invite gets its own token and a 24 hour life."""
    now = timezone.now()
    first, first_token = create_registration_invite(staff, now=now)
    _, second_token = create_registration_invite(staff, now=now)

    assert first_token != second_token
    assert first.expires_at == now + timedelta(hours=24) == now + INVITE_TTL


def test_find_valid_invite_accepts_only_unconsumed_unexpired_invites(staff: User) -> None:
    """A lookup by token fails for an unknown, expired or consumed invite."""
    invite, token = create_registration_invite(staff)
    assert find_valid_invite(token) == invite
    assert find_valid_invite("not-a-token") is None
    assert find_valid_invite("") is None
    assert find_valid_invite("x" * 5000) is None

    invite.consumed_at = timezone.now()
    invite.save(update_fields=["consumed_at"])
    assert find_valid_invite(token) is None

    invite.consumed_at = None
    invite.expires_at = timezone.now() - timedelta(seconds=1)
    invite.save(update_fields=["consumed_at", "expires_at"])
    assert find_valid_invite(token) is None


def test_invite_string_never_includes_the_token(staff: User) -> None:
    """Logging or displaying an invite cannot leak its token or digest."""
    invite, token = create_registration_invite(staff, note="Canvas")

    assert token not in str(invite)
    assert invite.token_hash not in str(invite)


def test_invite_url_is_built_from_the_public_base_url(settings: Any) -> None:
    """The URL shown to staff comes from settings, with no trailing-slash doubling."""
    settings.ENGAGE_PUBLIC_BASE_URL = "https://engage.example.edu/"

    assert registration_invite_url("abc") == "https://engage.example.edu/lti/register/abc/"


@pytest.mark.parametrize(
    ("base_url", "debug"),
    [
        ("", False),
        ("", True),
        ("http://testserver", False),
        ("http://engage.example.edu", False),
    ],
)
def test_public_base_url_refuses_values_a_platform_could_not_use(
    settings: Any, base_url: str, debug: bool
) -> None:
    """Empty, placeholder and plain-http values are unusable outside DEBUG (empty everywhere)."""
    settings.ENGAGE_PUBLIC_BASE_URL = base_url
    settings.DEBUG = debug

    with pytest.raises(PublicUrlNotConfiguredError):
        public_base_url()


def test_public_base_url_allows_the_dev_placeholder_only_under_debug(settings: Any) -> None:
    """DEBUG may use plain http, because moodle-docker and local runs have no TLS."""
    settings.ENGAGE_PUBLIC_BASE_URL = "http://localhost:8123"
    settings.DEBUG = True

    assert public_base_url() == "http://localhost:8123"


# ---------------------------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_migration_0006_keeps_existing_registrations_manual_and_enabled() -> None:
    """Upgrading keeps every registration as it was, marked manual and still enabled."""
    before = [("lti", "0005_remove_toolkey_lti_tool_key_single_active_and_more")]
    executor = MigrationExecutor(connection)
    executor.migrate(before)
    try:
        old_registration = executor.loader.project_state(before).apps.get_model(
            "lti", "LTIRegistration"
        )
        old_registration.objects.create(
            issuer="https://lms.example.edu",
            client_id="upgrade-client",
            auth_login_url="https://lms.example.edu/auth",
            auth_token_url="https://lms.example.edu/token",
            platform_jwks_url="https://lms.example.edu/jwks",
        )
    finally:
        latest = MigrationExecutor(connection)
        latest.migrate(latest.loader.graph.leaf_nodes())

    upgraded = LTIRegistration.objects.get(client_id="upgrade-client")
    assert upgraded.enabled is True
    assert upgraded.source == LTIRegistration.Source.MANUAL
    assert upgraded.platform_family == ""
    assert upgraded.platform_version == ""
    assert upgraded.registration_client_uri == ""
    LTIRegistration.objects.all().delete()


# ---------------------------------------------------------------------------------------------
# Happy paths
# ---------------------------------------------------------------------------------------------


def test_moodle_registration_creates_a_disabled_registration_and_consumes_the_invite(
    moodle: FakePlatform, invite: tuple[RegistrationInvite, str]
) -> None:
    """A Moodle-shaped platform registers: disabled, dynamic, with its deployment, invite used."""
    stored_invite, token = invite
    config, reply = moodle.fixture.config, moodle.fixture.reply

    registration = go(moodle, token)

    registration.refresh_from_db()
    assert registration.enabled is False
    assert registration.source == LTIRegistration.Source.DYNAMIC
    assert registration.issuer == config["issuer"]
    assert registration.client_id == reply["client_id"]
    assert registration.auth_login_url == config["authorization_endpoint"]
    assert registration.auth_token_url == config["token_endpoint"]
    assert registration.platform_jwks_url == config["jwks_uri"]
    assert registration.platform_family == "moodle" == config[PLATFORM_CLAIM]["product_family_code"]
    assert registration.platform_version == config[PLATFORM_CLAIM]["version"][:64]
    assert registration.login_provider is None
    deployment = registration.deployments.get()
    assert deployment.deployment_id == reply[TOOL_CLAIM]["deployment_id"]
    stored_invite.refresh_from_db()
    assert stored_invite.consumed_at is not None
    assert stored_invite.registration == registration
    assert find_valid_invite(token) is None


def test_the_posted_registration_is_built_from_the_public_base_url(
    moodle: FakePlatform, token: str
) -> None:
    """The client registration carries the plan's fields, with every URL on the public origin."""
    go(moodle, token)

    [post] = moodle.posts
    assert post.url == moodle.fixture.registration_endpoint
    body = post.body
    assert body == build_registration_request(
        PUBLIC, scopes_supported=moodle.fixture.config["scopes_supported"]
    )
    assert body["application_type"] == "web"
    assert body["response_types"] == ["id_token"]
    assert set(body["grant_types"]) == {"implicit", "client_credentials"}
    assert body["initiate_login_uri"] == f"{PUBLIC}/lti/login/"
    assert body["redirect_uris"] == [f"{PUBLIC}/lti/launch/"]
    assert body["jwks_uri"] == f"{PUBLIC}/lti/jwks/"
    assert body["client_name"] == "Engage"
    assert body["token_endpoint_auth_method"] == "private_key_jwt"
    assert body["scope"] == " ".join(LTI_ADVANTAGE_DESIRED_SCOPES)
    tool = body[TOOL_CLAIM]
    assert tool["domain"] == "engage.example.edu"
    assert tool["target_link_uri"] == f"{PUBLIC}/lti/launch/"
    assert {message["type"] for message in tool["messages"]} == {
        "LtiResourceLinkRequest",
        "LtiDeepLinkingRequest",
    }
    assert "logo_uri" not in body  # there is no icon asset to point at yet


def test_tool_domain_keeps_the_port_of_the_public_base_url(
    moodle: FakePlatform, token: str, settings: Any
) -> None:
    """Moodle answers 400 domain_targetlinkuri_mismatch unless domain is host:port of the target."""
    settings.ENGAGE_PUBLIC_BASE_URL = "https://engage.example.edu:8443"

    go(moodle, token)

    [post] = moodle.posts
    assert post.body is not None
    tool = post.body[TOOL_CLAIM]
    assert tool["domain"] == "engage.example.edu:8443"
    assert tool["target_link_uri"] == "https://engage.example.edu:8443/lti/launch/"


def test_moodle_bare_string_400_is_a_registration_rejection(
    moodle: FakePlatform, token: str
) -> None:
    """Moodle's errors are bare text/html strings, not JSON; they map to registration_rejected."""
    moodle.post_status = 400
    moodle.post_body = b"domain_targetlinkuri_mismatch"

    assert code_of(moodle, token) == "registration_rejected"
    assert_nothing_registered_and_invite_reusable(token)


def test_moodle_200_reply_without_client_uri_or_access_token_registers(
    moodle: FakePlatform, token: str
) -> None:
    """The real Moodle reply is 200, has no registration_client_uri and no access token."""
    assert "registration_client_uri" not in moodle.fixture.reply
    assert "registration_access_token" not in moodle.fixture.reply
    moodle.post_status = 200

    registration = go(moodle, token)

    assert registration.registration_client_uri == ""
    assert registration.enabled is False
    assert registration.deployments.get().deployment_id == "1"  # a string in the real sample
    assert registration.platform_family == "moodle"


def test_the_posted_registration_never_uses_the_request_host_header(
    moodle: FakePlatform, token: str, client: Client, settings: Any
) -> None:
    """A forged Host or X-Forwarded-Host cannot change a URL the platform will call."""
    settings.ALLOWED_HOSTS = ["evil.example", "testserver"]

    response = client.get(
        reverse("lti:register", kwargs={"invite_token": token}),
        {"openid_configuration": moodle.fixture.config_url, "registration_token": REG_TOKEN},
        HTTP_HOST="evil.example",
        HTTP_X_FORWARDED_HOST="evil.example",
    )

    assert response.status_code == 200
    [post] = moodle.posts
    assert "evil.example" not in json.dumps(post.body)
    assert post.body == build_registration_request(
        PUBLIC, scopes_supported=moodle.fixture.config["scopes_supported"]
    )


def test_canvas_registration_without_a_deployment_id_creates_no_deployment(
    canvas: FakePlatform, token: str
) -> None:
    """Canvas returns no deployment_id, so staff must add one: Engage never invents it."""
    registration = go(canvas, token)

    assert registration.platform_family == "canvas"
    assert registration.platform_version == "vCloud"
    assert registration.auth_login_url == "https://sso.canvaslms.com/api/lti/authorize_redirect"
    assert registration.client_id == canvas.fixture.reply["client_id"]
    assert registration.enabled is False
    assert LTIDeployment.objects.count() == 0
    assert canvas.posts[0].body is not None
    assert canvas.posts[0].body[TOOL_CLAIM]["custom_parameters"] == {
        "canvas_course_id": "$Canvas.course.id",
        "canvas_user_id": "$Canvas.user.id",
    }


def test_canvas_split_origin_registration_and_launch_csp_frame_ancestors(
    canvas: FakePlatform, staff: User, token: str, client: Client
) -> None:
    """Default Canvas fixture registers split-origin sso.canvaslms.com + canvas.instructure.com."""
    reg_response = _open(client, canvas, token)
    assert reg_response.status_code == 200
    assert _csp(reg_response)["frame-ancestors"] == "https://canvas.instructure.com"

    registration = LTIRegistration.objects.get(issuer="https://canvas.instructure.com")
    assert registration.auth_login_url == "https://sso.canvaslms.com/api/lti/authorize_redirect"
    assert approve_registration(registration, approved_by=staff) is True

    login_response = client.get(
        "/lti/login/",
        {
            "iss": registration.issuer,
            "client_id": registration.client_id,
            "login_hint": "canvas-user-1",
            "lti_message_hint": "msg-1",
            "target_link_uri": "http://testserver/lti/launch/",
        },
    )
    assert login_response.status_code == 302
    assert login_response["Location"].startswith(
        "https://sso.canvaslms.com/api/lti/authorize_redirect"
    )
    ancestors = _csp(login_response)["frame-ancestors"]
    assert "https://canvas.instructure.com" in ancestors
    assert "https://sso.canvaslms.com" in ancestors


def test_canvas_registration_accepts_a_canvas_provider_for_shared_issuer(
    canvas: FakePlatform, staff: User
) -> None:
    """Canvas's shared issuer is trusted only for a Canvas-kind login provider."""
    provider = LoginProvider.objects.create(
        kind="canvas",
        name="Campus Canvas",
        client_id="canvas-login",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url="https://school.instructure.com",
    )
    _, invite_token = create_registration_invite(staff, login_provider=provider)

    registration = go(canvas, invite_token)

    assert registration.login_provider == provider
    assert canvas.posts[0].body is not None
    assert canvas.posts[0].body[TOOL_CLAIM]["custom_parameters"] == {
        "canvas_course_id": "$Canvas.course.id",
        "canvas_user_id": "$Canvas.user.id",
    }


def test_canvas_shared_issuer_does_not_accept_a_moodle_provider(
    canvas: FakePlatform, staff: User
) -> None:
    """The Canvas shared issuer exception cannot be used to bind another LMS provider."""
    provider = LoginProvider.objects.create(
        kind="moodle",
        name="Campus Moodle",
        client_id="moodle-login",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url="https://moodle.example.edu",
    )
    _, invite_token = create_registration_invite(staff, login_provider=provider)

    assert code_of(canvas, invite_token) == "issuer_mismatch"
    assert_nothing_registered_and_invite_reusable(invite_token)


def test_approval_transfers_canvas_provider_for_shared_issuer(
    staff: User,
) -> None:
    """Superseding a Canvas shared-issuer registration keeps its Canvas login provider."""
    provider = LoginProvider.objects.create(
        kind="canvas",
        name="Campus Canvas",
        client_id="canvas-login",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url="https://school.instructure.com",
    )
    old_registration = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="canvas-old-client",
        auth_login_url="https://school.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://school.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        login_provider=provider,
        enabled=True,
    )
    pending_registration = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="canvas-new-client",
        auth_login_url="https://school.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://school.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        enabled=False,
    )

    assert approve_registration(pending_registration, approved_by=staff, supersede_same_issuer=True)

    old_registration.refresh_from_db()
    pending_registration.refresh_from_db()
    assert old_registration.enabled is False
    assert pending_registration.login_provider == provider


def test_canvas_shared_issuer_approval_isolates_distinct_and_ambiguous_tenants(
    admin_client: Client, staff: User
) -> None:
    """Approving another Canvas tenant never disables or steals Tenant A's assets or provider."""
    from django.test import override_settings

    from engage.accounts.models import User as AccountUser
    from engage.connectors.models import Connector
    from engage.secret_store import encrypt, generate_key

    provider_a = LoginProvider.objects.create(
        kind="canvas",
        name="Tenant A Canvas",
        client_id="canvas-login-a",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url="https://tenant-a.instructure.com",
    )
    reg_a = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="tenant-a-client",
        auth_login_url="https://tenant-a.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://tenant-a.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        login_provider=provider_a,
        enabled=True,
        source=LTIRegistration.Source.DYNAMIC,
    )
    with override_settings(ENGAGE_SECRETS_KEYS=(generate_key(),)):
        connector_a = Connector.objects.create(
            kind=Connector.Kind.CANVAS,
            name="Tenant A Connector",
            base_url="https://tenant-a.instructure.com",
            registration=reg_a,
            login_provider=provider_a,
            client_secret_encrypted=encrypt("canvas-tok-a"),
        )
    learner_a = AccountUser.objects.create_user(email="learner@tenant-a.edu")
    identity_a = LTIIdentity.objects.create(registration=reg_a, subject="sub-a", user=learner_a)

    reg_b = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="tenant-b-client",
        auth_login_url="https://tenant-b.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://tenant-b.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        enabled=False,
        source=LTIRegistration.Source.DYNAMIC,
    )
    reg_ambiguous = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="tenant-shared-sso-client",
        auth_login_url="https://sso.canvaslms.com/api/lti/authorize_redirect",
        auth_token_url="https://sso.canvaslms.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        enabled=False,
        source=LTIRegistration.Source.DYNAMIC,
    )

    assert same_issuer_registrations(reg_a) == []
    assert same_issuer_registrations(reg_b) == []
    assert same_issuer_registrations(reg_ambiguous) == []

    preview_html = _approve_post(admin_client, [reg_b]).content.decode()
    assert reg_a.client_id not in preview_html
    assert 'id="id_supersede_same_issuer"' not in preview_html

    assert approve_registration(reg_b, approved_by=staff, supersede_same_issuer=True) is True
    assert (
        approve_registration(reg_ambiguous, approved_by=staff, supersede_same_issuer=True) is True
    )

    reg_a.refresh_from_db()
    reg_b.refresh_from_db()
    reg_ambiguous.refresh_from_db()
    connector_a.refresh_from_db()
    identity_a.refresh_from_db()

    assert reg_a.enabled is True
    assert reg_a.login_provider == provider_a
    assert reg_b.enabled is True
    assert reg_b.login_provider is None
    assert reg_ambiguous.enabled is True
    assert reg_ambiguous.login_provider is None
    assert connector_a.registration == reg_a
    assert identity_a.registration == reg_a


def test_canvas_shared_issuer_supersede_scoped_to_matching_concrete_tenant(staff: User) -> None:
    """Superseding on shared Canvas issuer transfers only the matching institution's state."""
    from django.test import override_settings

    from engage.accounts.models import User as AccountUser
    from engage.connectors.models import Connector
    from engage.secret_store import encrypt, generate_key

    provider_a = LoginProvider.objects.create(
        kind="canvas",
        name="Tenant A Canvas",
        client_id="canvas-login-a",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url="https://tenant-a.instructure.com",
    )
    provider_b = LoginProvider.objects.create(
        kind="canvas",
        name="Tenant B Canvas",
        client_id="canvas-login-b",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url="https://tenant-b.instructure.com",
    )
    reg_a = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="tenant-a-old",
        auth_login_url="https://sso.canvaslms.com/api/lti/authorize_redirect",
        auth_token_url="https://sso.canvaslms.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        login_provider=provider_a,
        enabled=True,
    )
    reg_b = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="tenant-b-active",
        auth_login_url="https://tenant-b.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://tenant-b.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        login_provider=provider_b,
        enabled=True,
    )
    with override_settings(ENGAGE_SECRETS_KEYS=(generate_key(),)):
        connector_a = Connector.objects.create(
            kind=Connector.Kind.CANVAS,
            name="Tenant A Connector",
            base_url="https://tenant-a.instructure.com",
            registration=reg_a,
            login_provider=provider_a,
            client_secret_encrypted=encrypt("canvas-tok-a"),
        )
        connector_b = Connector.objects.create(
            kind=Connector.Kind.CANVAS,
            name="Tenant B Connector",
            base_url="https://tenant-b.instructure.com",
            registration=reg_b,
            login_provider=provider_b,
            client_secret_encrypted=encrypt("canvas-tok-b"),
        )
    user_a = AccountUser.objects.create_user(email="user-a@tenant-a.edu")
    user_b = AccountUser.objects.create_user(email="user-b@tenant-b.edu")
    identity_a = LTIIdentity.objects.create(registration=reg_a, subject="sub-a", user=user_a)
    identity_b = LTIIdentity.objects.create(registration=reg_b, subject="sub-b", user=user_b)

    reg_a_new = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="tenant-a-new",
        auth_login_url="https://tenant-a.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://tenant-a.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        enabled=False,
    )

    assert same_issuer_registrations(reg_a_new) == [reg_a]
    assert approve_registration(reg_a_new, approved_by=staff, supersede_same_issuer=True) is True

    reg_a.refresh_from_db()
    reg_a_new.refresh_from_db()
    reg_b.refresh_from_db()
    connector_a.refresh_from_db()
    connector_b.refresh_from_db()
    identity_a.refresh_from_db()
    identity_b.refresh_from_db()

    assert reg_a.enabled is False
    assert reg_a_new.enabled is True
    assert reg_a_new.login_provider == provider_a
    assert connector_a.registration == reg_a_new
    assert identity_a.registration == reg_a_new

    assert reg_b.enabled is True
    assert reg_b.login_provider == provider_b
    assert connector_b.registration == reg_b
    assert identity_b.registration == reg_b


def test_registration_pairs_the_invites_login_provider(moodle: FakePlatform, staff: User) -> None:
    """The login provider chosen when the invite was minted is attached to the registration."""
    provider = LoginProvider.objects.create(
        kind="openedx",
        name="Campus LMS",
        client_id="c",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url="https://lms.example.edu",
    )
    _, token = create_registration_invite(staff, login_provider=provider)

    registration = go(moodle, token)

    assert registration.login_provider == provider


@pytest.mark.parametrize(
    ("deployment_value", "expected"),
    [("7", "7"), (7, "7"), (" 7", None), ("", None), (None, None), (True, None), ("x" * 256, None)],
)
def test_deployment_id_is_coerced_and_only_stored_when_usable(
    moodle: FakePlatform, token: str, deployment_value: Any, expected: str | None
) -> None:
    """Moodle's string and an integer both work; empty, boolean, spaced or oversize ones do not."""
    moodle.fixture.reply[TOOL_CLAIM]["deployment_id"] = deployment_value

    registration = go(moodle, token)

    stored = list(registration.deployments.values_list("deployment_id", flat=True))
    assert stored == ([expected] if expected else [])


def test_a_top_level_deployment_id_is_accepted(canvas: FakePlatform, token: str) -> None:
    """A platform that puts deployment_id outside the tool configuration still gets one."""
    canvas.fixture.reply["deployment_id"] = 12

    registration = go(canvas, token)

    assert list(registration.deployments.values_list("deployment_id", flat=True)) == ["12"]


def test_registration_client_uri_is_stored_only_when_it_is_a_valid_url(
    moodle: FakePlatform, staff: User
) -> None:
    """The informational URI is kept for a real URL and dropped otherwise."""
    moodle.fixture.reply["registration_client_uri"] = f"{moodle.fixture.issuer}/mod/lti/reg/9"
    _, first = create_registration_invite(staff)
    kept = go(moodle, first)
    assert kept.registration_client_uri == f"{moodle.fixture.issuer}/mod/lti/reg/9"

    moodle.fixture.reply["registration_client_uri"] = "javascript:alert(1)"
    moodle.fixture.reply["client_id"] = "second-client"
    _, second = create_registration_invite(staff)
    dropped = go(moodle, second)
    assert dropped.registration_client_uri == ""


# ---------------------------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------------------------


def _stored_text() -> str:
    """Return every stored field of every registration, deployment and invite as one string."""
    chunks: list[str] = []
    for model in (LTIRegistration, LTIDeployment, RegistrationInvite):
        for row in model.objects.all():
            chunks.extend(str(getattr(row, field.name)) for field in model._meta.fields)
    return "\n".join(chunks)


def test_registration_token_is_sent_only_as_a_bearer_header_to_the_registration_endpoint(
    moodle: FakePlatform, token: str
) -> None:
    """The platform's token authorises the POST and nothing else: not the GET, not the body."""
    go(moodle, token)

    [get] = moodle.gets
    [post] = moodle.posts
    assert not {key.lower() for key in get.headers} & {"authorization"}
    assert post.headers["Authorization"] == f"Bearer {REG_TOKEN}"
    assert REG_TOKEN not in json.dumps(post.body)
    assert REG_TOKEN not in post.url
    assert REG_TOKEN not in get.url


def test_no_registration_token_means_no_authorization_header(
    moodle: FakePlatform, token: str
) -> None:
    """A platform that sends no token gets no Authorization header at all."""
    go(moodle, token, registration_token="")

    assert all("authorization" not in {key.lower() for key in c.headers} for c in moodle.calls)


def test_no_secret_is_ever_stored(moodle: FakePlatform, token: str) -> None:
    """No registration token, access token or invite token reaches the database."""
    moodle.fixture.reply["registration_access_token"] = ACCESS_TOKEN
    moodle.fixture.reply["registration_client_uri"] = f"{moodle.fixture.issuer}/reg/1"

    go(moodle, token)

    stored = _stored_text()
    assert REG_TOKEN not in stored
    assert ACCESS_TOKEN not in stored
    assert token not in stored


@pytest.mark.parametrize(
    "bad_token",
    ["has space", "line\nbreak", "tab\there", "x" * 4097, "ünïcode", "a\r\nHost: evil"],
)
def test_a_registration_token_that_could_split_a_header_is_refused(
    moodle: FakePlatform, token: str, bad_token: str
) -> None:
    """Whitespace, control and non-ASCII characters never reach the Authorization header."""
    assert code_of(moodle, token, registration_token=bad_token) == "config_invalid"
    assert moodle.calls == []
    assert_nothing_registered_and_invite_reusable(token)


# ---------------------------------------------------------------------------------------------
# Invites: invite-only, single use, expiry, retry
# ---------------------------------------------------------------------------------------------


def test_registration_requires_a_valid_invite_and_makes_no_request_without_one(
    moodle: FakePlatform, staff: User
) -> None:
    """An unknown token is refused before the platform is contacted."""
    assert code_of(moodle, "not-a-real-invite") == "invite_invalid"
    assert moodle.calls == []
    assert LTIRegistration.objects.count() == 0


def test_an_expired_invite_is_refused(
    moodle: FakePlatform, invite: tuple[RegistrationInvite, str]
) -> None:
    """Invites die after 24 hours."""
    stored, token = invite
    stored.expires_at = timezone.now() - timedelta(seconds=1)
    stored.save(update_fields=["expires_at"])

    assert code_of(moodle, token) == "invite_invalid"
    assert moodle.calls == []


def test_an_invite_is_single_use(moodle: FakePlatform, token: str) -> None:
    """A second registration with the same invite is refused without contacting the platform."""
    go(moodle, token)
    calls_after_first = len(moodle.calls)

    assert code_of(moodle, token) == "invite_invalid"

    assert len(moodle.calls) == calls_after_first
    assert LTIRegistration.objects.count() == 1


@pytest.mark.parametrize(
    "script",
    [
        pytest.param({"config_error": GuardError(REASON_TRANSPORT)}, id="config-timeout"),
        pytest.param({"config_error": GuardError(REASON_UNRESOLVABLE)}, id="config-dns"),
        pytest.param({"config_status": 503}, id="config-503"),
        pytest.param({"post_error": GuardError(REASON_TRANSPORT)}, id="post-timeout"),
        pytest.param({"post_status": 503}, id="post-503"),
        pytest.param({"post_status": 400}, id="post-400"),
    ],
)
def test_a_platform_error_does_not_consume_the_invite_so_a_retry_works(
    moodle: FakePlatform, token: str, script: dict[str, Any]
) -> None:
    """Transient and permanent platform errors both leave the invite for another attempt."""
    for name, value in script.items():
        setattr(moodle, name, value)
    with pytest.raises(RegistrationError):
        go(moodle, token)
    assert_nothing_registered_and_invite_reusable(token)

    moodle.config_error = None
    moodle.config_status = 200
    moodle.post_error = None
    moodle.post_status = 201
    registration = go(moodle, token)

    assert LTIRegistration.objects.get() == registration
    assert find_valid_invite(token) is None


def test_a_missing_public_url_is_reported_before_any_request(
    moodle: FakePlatform, token: str, settings: Any
) -> None:
    """With no ENGAGE_PUBLIC_BASE_URL there is nothing to register, and no call is made."""
    settings.ENGAGE_PUBLIC_BASE_URL = ""

    assert code_of(moodle, token) == "not_configured"
    assert moodle.calls == []
    assert find_valid_invite(token) is not None


# ---------------------------------------------------------------------------------------------
# Duplicates
# ---------------------------------------------------------------------------------------------


def test_a_duplicate_issuer_and_client_id_is_refused_and_keeps_the_invite(
    moodle: FakePlatform, token: str
) -> None:
    """A re-registration that returns an existing (issuer, client_id) pair changes nothing."""
    existing = LTIRegistration.objects.create(
        issuer=moodle.fixture.issuer,
        client_id=moodle.fixture.reply["client_id"],
        auth_login_url="https://old.example.edu/auth",
        auth_token_url="https://old.example.edu/token",
        platform_jwks_url="https://old.example.edu/jwks",
    )

    assert code_of(moodle, token) == "duplicate_registration"

    existing.refresh_from_db()
    assert existing.auth_login_url == "https://old.example.edu/auth"
    assert existing.enabled is True
    assert LTIRegistration.objects.count() == 1
    assert LTIDeployment.objects.count() == 0
    assert find_valid_invite(token) is not None


def test_a_new_client_id_for_a_known_issuer_is_a_new_registration(
    moodle: FakePlatform, token: str
) -> None:
    """Same platform, new client: allowed. Only an identical pair is a duplicate."""
    LTIRegistration.objects.create(
        issuer=moodle.fixture.issuer,
        client_id="an-older-client",
        auth_login_url="https://old.example.edu/auth",
        auth_token_url="https://old.example.edu/token",
        platform_jwks_url="https://old.example.edu/jwks",
    )

    go(moodle, token)

    assert LTIRegistration.objects.count() == 2


# ---------------------------------------------------------------------------------------------
# Configuration validation
# ---------------------------------------------------------------------------------------------

LMS = "https://lms.example.edu"


def _set(path: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def mutate(config: dict[str, Any]) -> None:
        config[path] = value

    return mutate


def _drop(path: str) -> Callable[[dict[str, Any]], None]:
    def mutate(config: dict[str, Any]) -> None:
        config.pop(path, None)

    return mutate


def _platform_field(name: str, value: Any = None, *, drop: bool = False) -> Callable[..., None]:
    def mutate(config: dict[str, Any]) -> None:
        if drop:
            config[PLATFORM_CLAIM].pop(name, None)
        else:
            config[PLATFORM_CLAIM][name] = value

    return mutate


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        pytest.param(
            _set("issuer", "https://sub.lms.example.edu"), "issuer_mismatch", id="subdomain"
        ),
        pytest.param(_set("issuer", f"{LMS}:8443"), "issuer_mismatch", id="other-port"),
        pytest.param(
            _set("issuer", "https://lms.example.edu.attacker.io"),
            "issuer_mismatch",
            id="prefix-attack",
        ),
        pytest.param(
            _set("issuer", "https://evil-lms.example.edu"), "issuer_mismatch", id="other-host"
        ),
        pytest.param(
            _set("issuer", "https://lms.example.edu@attacker.io"), "config_invalid", id="userinfo"
        ),
        pytest.param(
            _set("registration_endpoint", "https://attacker.io/mod/lti/openid-registration.php"),
            "issuer_mismatch",
            id="registration-endpoint-other-host",
        ),
        pytest.param(
            _set("registration_endpoint", f"{LMS}:9443/mod/lti/openid-registration.php"),
            "issuer_mismatch",
            id="registration-endpoint-other-port",
        ),
        pytest.param(
            _set("registration_endpoint", "https://lms.example.edu.attacker.io/register"),
            "issuer_mismatch",
            id="registration-endpoint-prefix-attack",
        ),
        pytest.param(
            _set("token_endpoint_auth_methods_supported", ["client_secret_basic"]),
            "config_invalid",
            id="no-private-key-jwt",
        ),
        pytest.param(
            _drop("token_endpoint_auth_methods_supported"), "config_invalid", id="no-auth-methods"
        ),
        pytest.param(
            _set("id_token_signing_alg_values_supported", ["ES256"]),
            "config_invalid",
            id="no-rs256",
        ),
        pytest.param(_drop(PLATFORM_CLAIM), "config_invalid", id="no-platform-configuration"),
        pytest.param(
            _set(PLATFORM_CLAIM, []), "config_invalid", id="platform-configuration-not-object"
        ),
        pytest.param(
            _platform_field("product_family_code", drop=True), "config_invalid", id="no-family"
        ),
        pytest.param(_platform_field("version", drop=True), "config_invalid", id="no-version"),
        pytest.param(
            _platform_field("messages_supported", drop=True), "config_invalid", id="no-messages"
        ),
        pytest.param(
            _platform_field("messages_supported", "nope"), "config_invalid", id="messages-not-list"
        ),
        pytest.param(_drop("issuer"), "config_invalid", id="no-issuer"),
        pytest.param(_set("issuer", 123), "config_invalid", id="issuer-not-string"),
        pytest.param(
            _drop("authorization_endpoint"), "config_invalid", id="no-authorization-endpoint"
        ),
        pytest.param(_drop("token_endpoint"), "config_invalid", id="no-token-endpoint"),
        pytest.param(_drop("jwks_uri"), "config_invalid", id="no-jwks-uri"),
        pytest.param(
            _drop("registration_endpoint"), "config_invalid", id="no-registration-endpoint"
        ),
        pytest.param(
            _set("token_endpoint", "/mod/lti/token.php"), "config_invalid", id="relative-endpoint"
        ),
        pytest.param(
            _set("jwks_uri", "http://lms.example.edu/certs.php"),
            "config_invalid",
            id="http-endpoint",
        ),
        pytest.param(
            _set("authorization_endpoint", "https://u:p@lms.example.edu/auth.php"),
            "config_invalid",
            id="endpoint-userinfo",
        ),
        pytest.param(
            _set("token_endpoint", f"{LMS}/token#frag"), "config_invalid", id="endpoint-fragment"
        ),
        pytest.param(
            _set("jwks_uri", f"{LMS}/" + "a" * 1100), "config_invalid", id="endpoint-too-long"
        ),
    ],
)
def test_invalid_platform_configuration_is_refused_before_anything_is_posted(
    moodle: FakePlatform, token: str, mutate: Callable[[dict[str, Any]], None], code: str
) -> None:
    """Every rule in the plan's step 3 fails with its own stable code, and nothing is posted."""
    mutate(moodle.fixture.config)

    assert code_of(moodle, token) == code

    assert moodle.posts == []
    assert_nothing_registered_and_invite_reusable(token)


def test_the_same_origin_written_differently_is_not_a_mismatch(
    moodle: FakePlatform, token: str
) -> None:
    """Origins are compared as parsed components: case and an explicit default port are equal."""
    moodle.fixture.config["issuer"] = "https://LMS.example.edu:443"
    moodle.fixture.config["registration_endpoint"] = (
        "https://lms.example.edu/mod/lti/openid-registration.php"
    )

    assert go(moodle, token).issuer == "https://LMS.example.edu:443"


def test_a_scheme_downgrade_between_url_and_issuer_is_a_mismatch(
    moodle: FakePlatform, token: str, settings: Any
) -> None:
    """Even where http is allowed (DEBUG), an http issuer is not the https URL's origin."""
    settings.DEBUG = True
    moodle.fixture.config["issuer"] = "http://lms.example.edu"
    moodle.fixture.config["registration_endpoint"] = "http://lms.example.edu/register"

    assert code_of(moodle, token) == "issuer_mismatch"


@pytest.mark.parametrize(
    ("script", "code"),
    [
        pytest.param({"config_status": 404}, "config_unreachable", id="404"),
        pytest.param({"config_status": 500}, "config_unreachable", id="500"),
        pytest.param({"config_status": 204}, "config_unreachable", id="not-200"),
        pytest.param(
            {"config_error": GuardError(REASON_REDIRECT)}, "config_unreachable", id="redirect"
        ),
        pytest.param(
            {"config_error": GuardError(REASON_TRANSPORT)}, "config_unreachable", id="transport"
        ),
        pytest.param(
            {"config_error": GuardError(REASON_UNRESOLVABLE)}, "config_unreachable", id="dns"
        ),
        pytest.param(
            {"config_error": GuardError(REASON_ENCODING)}, "config_unreachable", id="encoded"
        ),
        pytest.param(
            {"config_error": GuardError(REASON_TOO_LARGE)}, "config_invalid", id="too-large"
        ),
        pytest.param(
            {"config_error": GuardError(REASON_HOST_REFUSED)}, "config_invalid", id="private-host"
        ),
        pytest.param({"config_error": GuardError(REASON_URL)}, "config_invalid", id="bad-url"),
        pytest.param({"config_body": b"<html>not json</html>"}, "config_invalid", id="html"),
        pytest.param({"config_body": b"\xff\xfe"}, "config_invalid", id="not-utf8"),
        pytest.param({"config_body": b"[]"}, "config_invalid", id="array"),
        pytest.param({"config_body": b"[" * 100000}, "config_invalid", id="deeply-nested"),
    ],
)
def test_configuration_fetch_failures_map_to_stable_codes(
    moodle: FakePlatform, token: str, script: dict[str, Any], code: str
) -> None:
    """Redirects, outages and junk bodies map to a code, never a crash."""
    for name, value in script.items():
        setattr(moodle, name, value)

    assert code_of(moodle, token) == code

    assert moodle.posts == []
    assert_nothing_registered_and_invite_reusable(token)


def test_the_configuration_request_carries_the_size_cap_and_the_guard_flags(
    moodle: FakePlatform, token: str
) -> None:
    """The caps are passed down to the guard: 256 KB for config, 64 KB for the reply."""
    go(moodle, token)

    assert CONFIG_MAX_BYTES == 256 * 1024
    assert REGISTRATION_RESPONSE_MAX_BYTES == 64 * 1024
    assert moodle.gets[0].max_bytes == CONFIG_MAX_BYTES
    assert moodle.posts[0].max_bytes == REGISTRATION_RESPONSE_MAX_BYTES
    assert all(not c.allow_http and not c.allow_private for c in moodle.calls)


@pytest.mark.parametrize(
    ("debug", "override", "allow_http", "allow_private"),
    [
        (False, False, False, False),
        (False, True, False, False),  # the override is dead without DEBUG, even if set
        (True, False, True, False),
        (True, True, True, True),
    ],
)
def test_private_host_override_applies_only_under_debug(
    moodle: FakePlatform,
    token: str,
    settings: Any,
    debug: bool,
    override: bool,
    allow_http: bool,
    allow_private: bool,
) -> None:
    """Both the GET and the POST get the same switches, and DEBUG gates the override."""
    settings.DEBUG = debug
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = override

    go(moodle, token)

    assert [(c.allow_http, c.allow_private) for c in moodle.calls] == [
        (allow_http, allow_private)
    ] * 2


# ---------------------------------------------------------------------------------------------
# Registration POST failures
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("script", "code"),
    [
        pytest.param(
            {"post_status": 400, "post_body": b'{"error": "invalid_redirect_uri"}'},
            "registration_rejected",
            id="400",
        ),
        pytest.param({"post_status": 401}, "registration_rejected", id="401"),
        pytest.param({"post_status": 500}, "registration_rejected", id="500"),
        pytest.param(
            {"post_error": GuardError(REASON_REDIRECT)}, "registration_rejected", id="redirect"
        ),
        pytest.param(
            {"post_error": GuardError(REASON_TOO_LARGE)}, "registration_rejected", id="too-large"
        ),
        pytest.param(
            {"post_error": GuardError(REASON_TRANSPORT)}, "config_unreachable", id="transport"
        ),
        pytest.param(
            {"post_error": GuardError(REASON_HOST_REFUSED)}, "config_invalid", id="private-host"
        ),
        pytest.param({"post_body": b"not json"}, "registration_rejected", id="not-json"),
        pytest.param({"post_body": b"[]"}, "registration_rejected", id="array"),
        pytest.param({"post_body": b"{}"}, "registration_rejected", id="no-client-id"),
        pytest.param(
            {"post_body": b'{"client_id": ""}'}, "registration_rejected", id="empty-client-id"
        ),
        pytest.param(
            {"post_body": b'{"client_id": true}'}, "registration_rejected", id="bool-client-id"
        ),
        pytest.param(
            {"post_body": b'{"client_id": {"a": 1}}'},
            "registration_rejected",
            id="object-client-id",
        ),
        pytest.param(
            {"post_body": json.dumps({"client_id": "c" * 256}).encode()},
            "registration_rejected",
            id="long-client-id",
        ),
    ],
)
def test_registration_post_failures_map_to_stable_codes_and_keep_the_invite(
    moodle: FakePlatform, token: str, script: dict[str, Any], code: str
) -> None:
    """A refusal or a useless reply from the platform creates nothing and can be retried."""
    for name, value in script.items():
        setattr(moodle, name, value)

    assert code_of(moodle, token) == code

    assert_nothing_registered_and_invite_reusable(token)


def test_the_registration_post_goes_through_the_same_address_guard(
    moodle: FakePlatform, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A registration endpoint that now resolves to loopback is refused, with no connection."""
    real = http_guard.guarded_request

    def route(method: str, url: str, **kwargs: Any) -> Any:
        if method == "GET":
            return moodle(method, url, **kwargs)
        return real(method, url, **kwargs)

    def resolve_to_loopback(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr("engage.lti.registration.guarded_request", route)
    monkeypatch.setattr(http_guard.socket, "getaddrinfo", resolve_to_loopback)
    connect = mock.Mock(side_effect=AssertionError("a connection was attempted"))
    monkeypatch.setattr("urllib3.util.connection.create_connection", connect)

    assert code_of(moodle, token) == "config_invalid"

    connect.assert_not_called()
    assert_nothing_registered_and_invite_reusable(token)


# ---------------------------------------------------------------------------------------------
# The SSRF guard, through register_platform and the real network layer
# ---------------------------------------------------------------------------------------------


@pytest.fixture
def no_connections(monkeypatch: pytest.MonkeyPatch) -> mock.Mock:
    """Fail loudly if anything tries to open a socket."""
    connect = mock.Mock(side_effect=AssertionError("a connection was attempted"))
    monkeypatch.setattr("urllib3.util.connection.create_connection", connect)
    return connect


@pytest.mark.parametrize(
    "url",
    [
        "http://lms.example.edu/mod/lti/openid-configuration.php",
        "ftp://lms.example.edu/config",
        "https://user:pw@lms.example.edu/config",
        "https://lms.example.edu/config#fragment",
        "https://lms.example.edu:99999/config",
        "https://127.0.0.1/config",
        "https://localhost/config",
        "https://[::1]/config",
        "https://[::ffff:127.0.0.1]/config",
        "https://10.1.2.3/config",
        "https://192.168.0.10/config",
        "https://169.254.169.254/latest/meta-data/",
        "https://0.0.0.0/config",
        "https://224.0.0.1/config",
        "https://[fe80::1]/config",
        "https://[64:ff9b::7f00:1]/config",
    ],
)
def test_unsafe_openid_configuration_urls_are_refused_without_a_connection(
    token: str, no_connections: mock.Mock, url: str
) -> None:
    """Scheme, userinfo, fragment and every non-public address fail before any connection."""
    with pytest.raises(RegistrationError) as error:
        register_platform(token, url, REG_TOKEN)

    assert error.value.code == "config_invalid"
    no_connections.assert_not_called()
    assert_nothing_registered_and_invite_reusable(token)


@pytest.mark.parametrize("resolved", ["127.0.0.1", "10.0.0.5", "::1", "::ffff:127.0.0.1"])
def test_a_hostname_that_resolves_to_a_private_address_is_refused(
    token: str, no_connections: mock.Mock, monkeypatch: pytest.MonkeyPatch, resolved: str
) -> None:
    """The DNS-based SSRF: a public-looking name pointing at an internal address."""

    def fake(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        family = socket.AF_INET6 if ":" in resolved else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (resolved, port))]

    monkeypatch.setattr(http_guard.socket, "getaddrinfo", fake)

    with pytest.raises(RegistrationError) as error:
        register_platform(token, f"{LMS}/mod/lti/openid-configuration.php", REG_TOKEN)

    assert error.value.code == "config_invalid"
    no_connections.assert_not_called()
    assert_nothing_registered_and_invite_reusable(token)


def test_an_unresolvable_host_is_config_unreachable(
    token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host that does not resolve is an unreachable platform, not an internal error."""
    monkeypatch.setattr(http_guard.socket, "getaddrinfo", mock.Mock(side_effect=socket.gaierror))

    with pytest.raises(RegistrationError) as error:
        register_platform(token, f"{LMS}/mod/lti/openid-configuration.php", REG_TOKEN)

    assert error.value.code == "config_unreachable"


# ---------------------------------------------------------------------------------------------
# End to end over real sockets (the platform is a local server; DEBUG and the override are on)
# ---------------------------------------------------------------------------------------------


def _serve_platform(
    server: Any, host: str, *, reply: dict[str, Any] | None = None
) -> Callable[[RecordedRequest], StubResponse]:
    """Build a responder that serves a Moodle-shaped platform on ``host``."""
    root = f"http://{host}:{server.port}"
    platform = fixture("moodle")
    config = json.loads(json.dumps(platform.config).replace("https://lms.example.edu", root))

    def respond(request: RecordedRequest) -> StubResponse:
        if request.method == "GET" and request.path.startswith("/mod/lti/openid-configuration.php"):
            return StubResponse(
                200, json.dumps(config).encode(), {"Content-Type": "application/json"}
            )
        if request.method == "POST" and request.path == "/mod/lti/openid-registration.php":
            return StubResponse(
                200,  # Moodle answers 200, not 201
                json.dumps(reply or platform.reply).encode(),
                {"Content-Type": "application/json"},
            )
        return StubResponse(404)

    return respond


def test_end_to_end_registration_over_real_sockets(
    token: str,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    local_server: Callable[..., Any],
) -> None:
    """Names resolve to loopback (dev override), and the real guard talks to a real server."""
    settings.DEBUG = True
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = True
    settings.ENGAGE_PUBLIC_BASE_URL = "http://engage.example.test:8123"
    server = local_server()
    host = "lms.example.test"
    server.responder = _serve_platform(server, host)

    def fake(name: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(http_guard.socket, "getaddrinfo", fake)

    registration = register_platform(
        token,
        f"http://{host}:{server.port}/mod/lti/openid-configuration.php?x=1",
        REG_TOKEN,
    )

    get, post = server.requests
    assert get.headers["host"] == f"{host}:{server.port}"
    assert "authorization" not in get.headers
    assert post.headers["host"] == f"{host}:{server.port}"
    assert post.headers["authorization"] == f"Bearer {REG_TOKEN}"
    assert post.headers["content-type"] == "application/json"
    posted = json.loads(post.body)
    assert posted["jwks_uri"] == "http://engage.example.test:8123/lti/jwks/"
    assert registration.enabled is False
    assert registration.issuer == f"http://{host}:{server.port}"
    assert registration.deployments.get().deployment_id == "1"  # Moodle's type id


def test_end_to_end_redirect_and_oversize_are_refused_over_real_sockets(
    token: str,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    local_server: Callable[..., Any],
) -> None:
    """A 302 is config_unreachable, and a config over 256 KB is config_invalid."""
    settings.DEBUG = True
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = True
    server = local_server()
    monkeypatch.setattr(
        http_guard.socket,
        "getaddrinfo",
        lambda name, port, *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))
        ],
    )
    url = f"http://lms.example.test:{server.port}/mod/lti/openid-configuration.php"

    server.responder = lambda _req: StubResponse(302, headers={"Location": "http://evil.test/"})
    with pytest.raises(RegistrationError) as redirected:
        register_platform(token, url, "")
    assert redirected.value.code == "config_unreachable"
    assert len(server.requests) == 1  # the Location was never followed

    server.responder = lambda _req: StubResponse(
        200, chunks=[b" " * 65536] * 8
    )  # 512 KB, no length
    with pytest.raises(RegistrationError) as oversize:
        register_platform(token, url, "")
    assert oversize.value.code == "config_invalid"
    assert_nothing_registered_and_invite_reusable(token)


# ---------------------------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------------------------


def _register_url(invite_token: str) -> str:
    return reverse("lti:register", kwargs={"invite_token": invite_token})


def _open(client: Client, platform: FakePlatform, invite_token: str, **extra: Any) -> Any:
    return client.get(
        _register_url(invite_token),
        {"openid_configuration": platform.fixture.config_url, "registration_token": REG_TOKEN},
        **extra,
    )


def _csp(response: Any) -> dict[str, str]:
    directives = {}
    for part in response["Content-Security-Policy"].split(";"):
        name, _, value = part.strip().partition(" ")
        directives[name] = value
    return directives


def test_success_page_tells_the_platform_to_close_and_waits_for_approval(
    moodle: FakePlatform, token: str, client: Client
) -> None:
    """The result page, its close message, its nonce and its framing policy."""
    response = _open(client, moodle, token)

    html = response.content.decode()
    assert response.status_code == 200
    assert "Registered" in html
    assert "waiting for approval by Engage staff" in html
    assert 'subject: "org.imsglobal.lti.close"' in html
    assert "(window.opener || window.parent).postMessage" in html
    assert 'id="close-registration"' in html
    assert "closeRegistration();" in html  # closes on its own after success
    csp = _csp(response)
    nonce = re.search(r"'nonce-([^']+)'", csp["script-src"]).group(1)
    assert f'<script nonce="{nonce}">' in html
    assert f'<style nonce="{nonce}">' in html
    assert csp["style-src"] == csp["script-src"] == f"'nonce-{nonce}'"
    assert csp["default-src"] == "'none'"
    assert csp["frame-ancestors"] == moodle.fixture.issuer  # the validated config origin
    assert "X-Frame-Options" not in response
    assert response["Referrer-Policy"] == "no-referrer"
    assert "no-store" in response["Cache-Control"]
    assert not response.cookies


def test_each_page_gets_a_fresh_nonce(moodle: FakePlatform, staff: User, client: Client) -> None:
    """Nonces are per response, so a captured one is useless."""
    nonces = set()
    for _ in range(3):
        _, token = create_registration_invite(staff)
        moodle.fixture.reply["client_id"] = f"client-{len(nonces)}"
        nonces.add(
            re.search(
                r"nonce-([^']+)'", _open(client, moodle, token)["Content-Security-Policy"]
            ).group(1)
        )
    assert len(nonces) == 3


def test_an_invalid_invite_page_cannot_be_framed_by_anyone(
    moodle: FakePlatform, client: Client, db: None
) -> None:
    """Before an invite is accepted, frame-ancestors is 'none', with a close button."""
    response = _open(client, moodle, "not-a-real-invite")

    html = response.content.decode()
    assert response.status_code == 403
    assert _csp(response)["frame-ancestors"] == "'none'"
    assert response["X-Frame-Options"] == "DENY"
    assert "invite_invalid" in html
    assert 'subject: "org.imsglobal.lti.close"' in html
    assert "closeRegistration();" not in html  # an error waits for the person to read it
    assert moodle.calls == []


def test_a_platform_error_page_can_be_framed_by_that_platform_only(
    moodle: FakePlatform, token: str, client: Client
) -> None:
    """Once the configuration URL is valid, the platform that sent it may frame the error."""
    moodle.config_status = 503

    response = _open(client, moodle, token)

    assert response.status_code == 502
    assert _csp(response)["frame-ancestors"] == moodle.fixture.issuer
    assert "X-Frame-Options" not in response
    assert "config_unreachable" in response.content.decode()


@pytest.mark.parametrize("host", ["127.0.0.1", "lms.example.edu"])
def test_a_refused_configuration_url_gets_a_page_nobody_can_frame(
    token: str, client: Client, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    """A URL the guard refuses (loopback literal, or a name that resolves there) is not trusted.

    Its origin does not become a frame-ancestors source, so the error page stays unframeable.
    """
    monkeypatch.setattr(
        http_guard.socket,
        "getaddrinfo",
        lambda name, port, *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))
        ],
    )
    monkeypatch.setattr(
        "urllib3.util.connection.create_connection", mock.Mock(side_effect=AssertionError)
    )

    response = client.get(
        _register_url(token),
        {"openid_configuration": f"https://{host}/mod/lti/openid-configuration.php"},
    )

    assert response.status_code == 400
    assert "config_invalid" in response.content.decode()
    assert _csp(response)["frame-ancestors"] == "'none'"
    assert response["X-Frame-Options"] == "DENY"
    assert find_valid_invite(token) is not None


def test_platform_labels_are_cleaned_before_they_are_stored_or_logged(
    moodle: FakePlatform, token: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A newline in product_family_code cannot forge a log line, and is not stored."""
    moodle.fixture.config[PLATFORM_CLAIM]["product_family_code"] = "moodle\nERROR forged line\r"
    moodle.fixture.config[PLATFORM_CLAIM]["version"] = "4.5\x00\n"
    caplog.set_level(logging.DEBUG)

    registration = go(moodle, token)

    assert registration.platform_family == "moodleERROR forged line"
    assert registration.platform_version == "4.5"
    assert all("\n" not in record.getMessage() for record in caplog.records)


def test_a_platform_label_with_no_printable_text_is_refused(
    moodle: FakePlatform, token: str
) -> None:
    """A family made only of control characters counts as missing."""
    moodle.fixture.config[PLATFORM_CLAIM]["product_family_code"] = "\n\t "

    assert code_of(moodle, token) == "config_invalid"
    assert_nothing_registered_and_invite_reusable(token)


@pytest.mark.parametrize(
    ("script", "status", "code"),
    [
        ({"config_status": 500}, 502, "config_unreachable"),
        ({"config_body": b"nope"}, 400, "config_invalid"),
        ({"post_status": 400}, 502, "registration_rejected"),
    ],
)
def test_error_status_codes(
    moodle: FakePlatform,
    token: str,
    client: Client,
    script: dict[str, Any],
    status: int,
    code: str,
) -> None:
    """Each error code has its own HTTP status and shows its code."""
    for name, value in script.items():
        setattr(moodle, name, value)

    response = _open(client, moodle, token)

    assert response.status_code == status
    assert f'data-error-code="{code}"' in response.content.decode()


def test_issuer_mismatch_duplicate_and_not_configured_statuses(
    moodle: FakePlatform, token: str, client: Client, settings: Any
) -> None:
    """The remaining codes: 400, 409, 503."""
    moodle.fixture.config["issuer"] = "https://lms.example.edu.attacker.io"
    assert _open(client, moodle, token).status_code == 400

    moodle.fixture.config = fixture("moodle").config
    LTIRegistration.objects.create(
        issuer=moodle.fixture.issuer,
        client_id=moodle.fixture.reply["client_id"],
        auth_login_url="https://x.example.edu/a",
        auth_token_url="https://x.example.edu/t",
        platform_jwks_url="https://x.example.edu/j",
    )
    assert _open(client, moodle, token).status_code == 409

    settings.ENGAGE_PUBLIC_BASE_URL = ""
    assert _open(client, moodle, token).status_code == 503


def test_only_get_is_allowed(moodle: FakePlatform, token: str, client: Client) -> None:
    """The protocol page is a GET. A POST is refused and does not touch the invite."""
    response = client.post(
        _register_url(token), {"openid_configuration": moodle.fixture.config_url}
    )

    assert response.status_code == 405
    assert response["Allow"] == "GET"
    assert 'data-error-code="method_not_allowed"' in response.content.decode()
    assert moodle.calls == []
    assert find_valid_invite(token) is not None


def test_responses_carry_no_upstream_text_stack_trace_or_reflected_input(
    moodle: FakePlatform, token: str, client: Client
) -> None:
    """Upstream bodies, exception text and the query string never appear in a response."""
    moodle.post_status = 400
    moodle.post_body = (
        b'{"error": "invalid_client_metadata", "error_description": "UPSTREAM-SECRET-TEXT"}'
    )
    probe = f"{moodle.fixture.config_url}?q=<script>alert(1)</script>"

    response = client.get(
        _register_url(token), {"openid_configuration": probe, "registration_token": REG_TOKEN}
    )

    html = response.content.decode()
    assert response.status_code == 502
    for forbidden in (
        "UPSTREAM-SECRET-TEXT",
        "invalid_client_metadata",
        "alert(1)",
        "Traceback",
        REG_TOKEN,
        token,
    ):
        assert forbidden not in html


def test_an_unexpected_crash_is_a_generic_500_without_detail(
    moodle: FakePlatform, token: str, client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    """A bug mid-registration shows a generic page and logs only the exception class."""
    moodle.before_post = mock.Mock(side_effect=RuntimeError(f"boom {REG_TOKEN} {token}"))
    caplog.set_level(logging.DEBUG)

    response = _open(client, moodle, token)

    html = response.content.decode()
    assert response.status_code == 500
    assert "internal_error" in html
    assert "boom" not in html
    assert "RuntimeError" in caplog.text
    assert "boom" not in caplog.text
    assert REG_TOKEN not in caplog.text
    assert token not in caplog.text


# ---------------------------------------------------------------------------------------------
# Logs
# ---------------------------------------------------------------------------------------------


def _scenarios(moodle: FakePlatform, staff: User) -> list[tuple[str, dict[str, Any]]]:
    """Return (invite token, platform script) pairs that cover success and failure paths."""
    scripts: list[dict[str, Any]] = [
        {},
        {"config_status": 503},
        {"config_error": GuardError(REASON_REDIRECT)},
        {"config_body": b"nope"},
        {"post_status": 400, "post_body": b'{"error": "invalid_client_metadata"}'},
        {"post_error": GuardError(REASON_TRANSPORT)},
        {
            "post_body": json.dumps(
                {"client_id": "dup", "registration_access_token": ACCESS_TOKEN}
            ).encode()
        },
    ]
    return [(create_registration_invite(staff)[1], script) for script in scripts]


def test_neither_the_invite_token_nor_the_registration_token_reaches_any_log(
    moodle: FakePlatform, staff: User, client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    """Success and every failure path: capture all loggers at DEBUG and look for the secrets."""
    caplog.set_level(logging.DEBUG)
    secrets_seen: list[str] = [REG_TOKEN, ACCESS_TOKEN]
    defaults = {
        name: getattr(moodle, name)
        for name in (
            "config_status",
            "config_body",
            "config_error",
            "post_status",
            "post_body",
            "post_error",
        )
    }
    for invite_token, script in _scenarios(moodle, staff):
        for name, value in {**defaults, **script}.items():
            setattr(moodle, name, value)
        secrets_seen.append(invite_token)
        _open(client, moodle, invite_token)
    # An invalid invite, an exhausted invite, a bad method and a crash.
    for bad in ("forged-invite-" + "z" * 30, secrets_seen[2]):
        secrets_seen.append(bad)
        _open(client, moodle, bad)
    client.post(_register_url("post-token-" + "q" * 30))
    secrets_seen.append("post-token-" + "q" * 30)

    assert any("LTI dynamic registration" in record.getMessage() for record in caplog.records)
    for record in caplog.records:
        haystack = record.getMessage() + repr(vars(record))
        for secret in secrets_seen:
            assert secret not in haystack, (record.name, secret)
    for secret in secrets_seen:
        assert secret not in caplog.text
    # Django's request logger writes the path of every 4xx, and the path holds the invite token.
    assert [r for r in caplog.records if r.name == "django.request"] == []


# ---------------------------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------------------------


def test_error_catalog_has_the_plans_codes_and_messages_without_urls() -> None:
    """The six stable codes exist, and no message can leak a URL."""
    assert {
        "invite_invalid",
        "config_unreachable",
        "config_invalid",
        "issuer_mismatch",
        "registration_rejected",
        "duplicate_registration",
    } <= set(ERROR_CATALOG)
    for code, (status, message) in ERROR_CATALOG.items():
        assert status >= 400, code
        assert "http" not in message.lower(), code
        assert RegistrationError(code).message.startswith(message)


# ---------------------------------------------------------------------------------------------
# Concurrency (PostgreSQL only: SQLite has no row locks)
# ---------------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_postgres_two_concurrent_registrations_with_one_invite_create_exactly_one(
    monkeypatch: pytest.MonkeyPatch, race: Any
) -> None:
    """Both requests pass the unlocked check and POST, but only one wins the row lock."""
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row-lock semantics")
    staff = User.objects.create_user(email="race-staff@campus.edu", is_staff=True)
    invite, token = create_registration_invite(staff)
    platform = FakePlatform(fixture("moodle"))
    # Each caller must have POSTed before either writes, so both passed the unlocked invite check
    # and the outcome rests on select_for_update alone. The client ids differ, so the unique
    # (issuer, client_id) constraint cannot be what stops the second one.
    both_posted = threading.Barrier(2, timeout=20)
    platform.before_post = both_posted.wait
    platform.reply_for_call = lambda index: {
        **copy.deepcopy(platform.fixture.reply),
        "client_id": f"client-{index}",
    }
    monkeypatch.setattr("engage.lti.registration.guarded_request", platform)

    outcomes = race(lambda: go(platform, token), lambda: go(platform, token))

    errors = [o for o in outcomes if o is not None]
    assert len([o for o in outcomes if o is None]) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], RegistrationError)
    assert errors[0].code == "invite_invalid"
    assert len(platform.posts) == 2
    assert LTIRegistration.objects.count() == 1
    assert LTIDeployment.objects.count() == 1
    invite.refresh_from_db()
    assert invite.consumed_at is not None
    assert invite.registration == LTIRegistration.objects.get()


# ---------------------------------------------------------------------------------------------
# Admin: invites and approval
# ---------------------------------------------------------------------------------------------

INVITE_URL_RE = re.compile(r"https://engage\.example\.edu/lti/register/([A-Za-z0-9_-]+)/")


@pytest.fixture
def pending_registration(moodle: FakePlatform, token: str) -> LTIRegistration:
    """Return a registration created by Dynamic Registration, still awaiting approval."""
    return go(moodle, token)


def _provider() -> LoginProvider:
    return LoginProvider.objects.create(
        kind="openedx",
        name="Campus LMS",
        client_id="c",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url="https://lms.example.edu",
    )


def _approve_post(client: Client, registrations: list[LTIRegistration], **extra: str) -> Any:
    return client.post(
        reverse("admin:lti_ltiregistration_changelist"),
        {
            "action": "approve_and_enable",
            "_selected_action": [str(r.pk) for r in registrations],
            **extra,
        },
    )


def test_admin_creates_an_invite_and_shows_its_url_exactly_once(
    admin_client: Client, admin_user: User
) -> None:
    """The add page mints an invite, shows the URL in that response only, and stores a digest."""
    provider = _provider()
    form = admin_client.get(reverse("admin:lti_registrationinvite_add"))
    assert form.status_code == 200
    assert b"Campus LMS" in form.content

    response = admin_client.post(
        reverse("admin:lti_registrationinvite_add"),
        {"note": "Moodle production", "login_provider": str(provider.pk)},
    )

    assert response.status_code == 200
    match = INVITE_URL_RE.search(response.content.decode())
    assert match, "the invite URL is shown on the creation response"
    token = match.group(1)
    invite = RegistrationInvite.objects.get()
    assert invite.token_hash == _digest(token)
    assert (invite.created_by, invite.note, invite.login_provider) == (
        admin_user,
        "Moodle production",
        provider,
    )
    assert abs(invite.expires_at - (timezone.now() + INVITE_TTL)) < timedelta(minutes=1)
    assert "no-store" in response["Cache-Control"]
    assert response["Referrer-Policy"] == "no-referrer"
    assert token not in str(response.cookies)

    # Nowhere else shows it: not the list, not the detail page, not a message, not the session.
    for later in (
        admin_client.get(reverse("admin:lti_registrationinvite_changelist")),
        admin_client.get(reverse("admin:lti_registrationinvite_change", args=[invite.pk])),
        admin_client.get(reverse("admin:index")),
    ):
        assert token not in later.content.decode()
        assert invite.token_hash not in later.content.decode()
    assert token not in json.dumps(dict(admin_client.session.items()), default=str)


def test_invite_pages_need_staff_and_the_add_permission(client: Client, db: None) -> None:
    """Anonymous users go to login. Staff without the permission get a 403 and create nothing."""
    anonymous = client.get(reverse("admin:lti_registrationinvite_add"))
    assert anonymous.status_code == 302
    assert "/login/" in anonymous["Location"]

    plain_staff = User.objects.create_user(email="limited@campus.edu", is_staff=True)
    client.force_login(plain_staff)
    assert client.get(reverse("admin:lti_registrationinvite_add")).status_code == 403
    posted = client.post(reverse("admin:lti_registrationinvite_add"), {"note": "x"})
    assert posted.status_code == 403
    assert RegistrationInvite.objects.count() == 0


def test_invite_admin_creates_nothing_when_the_public_url_is_unusable(
    admin_client: Client, settings: Any
) -> None:
    """With no usable ENGAGE_PUBLIC_BASE_URL there is no form, and a POST mints nothing."""
    settings.ENGAGE_PUBLIC_BASE_URL = ""

    page = admin_client.get(reverse("admin:lti_registrationinvite_add"))
    posted = admin_client.post(reverse("admin:lti_registrationinvite_add"), {"note": "x"})

    assert b"cannot be created" in page.content
    assert posted.status_code == 200
    assert not INVITE_URL_RE.search(posted.content.decode())
    assert RegistrationInvite.objects.count() == 0


def test_invites_cannot_be_edited_in_admin(
    admin_client: Client, invite: tuple[RegistrationInvite, str]
) -> None:
    """The digest and expiry are fixed when the invite is minted."""
    stored, _ = invite
    url = reverse("admin:lti_registrationinvite_change", args=[stored.pk])

    assert admin_client.get(url).status_code == 200  # view-only
    assert admin_client.post(url, {"note": "changed"}).status_code == 403
    stored.refresh_from_db()
    assert stored.note == "Moodle production"


def test_the_registration_action_mints_a_reregistration_invite_with_the_same_provider(
    admin_client: Client, pending_registration: LTIRegistration
) -> None:
    """Selecting one registration and running the action pairs its login provider."""
    provider = _provider()
    pending_registration.login_provider = provider
    pending_registration.save()

    response = admin_client.post(
        reverse("admin:lti_ltiregistration_changelist"),
        {
            "action": "create_registration_invite",
            "_selected_action": [str(pending_registration.pk)],
        },
    )

    match = INVITE_URL_RE.search(response.content.decode())
    assert response.status_code == 200 and match
    invite = RegistrationInvite.objects.exclude(registration=pending_registration).get()
    assert invite.token_hash == _digest(match.group(1))
    assert invite.login_provider == provider


def test_the_registration_action_needs_exactly_one_registration(
    admin_client: Client, pending_registration: LTIRegistration
) -> None:
    """Two selected registrations mint nothing."""
    other = LTIRegistration.objects.create(
        issuer="https://other.example.edu",
        client_id="o",
        auth_login_url="https://other.example.edu/a",
        auth_token_url="https://other.example.edu/t",
        platform_jwks_url="https://other.example.edu/j",
    )
    before = RegistrationInvite.objects.count()

    response = admin_client.post(
        reverse("admin:lti_ltiregistration_changelist"),
        {
            "action": "create_registration_invite",
            "_selected_action": [str(pending_registration.pk), str(other.pk)],
        },
        follow=True,
    )

    assert b"Select exactly one registration" in response.content
    assert RegistrationInvite.objects.count() == before


def test_approval_shows_the_platform_and_issuer_and_changes_nothing_until_confirmed(
    admin_client: Client, pending_registration: LTIRegistration
) -> None:
    """The first step is a confirmation page. Only the confirming POST enables the registration."""
    LTIDeployment.objects.all().delete()

    page = _approve_post(admin_client, [pending_registration])

    html = page.content.decode()
    assert page.status_code == 200
    assert "moodle" in html
    assert pending_registration.issuer in html
    assert "Launches will fail until you add the platform" in html  # no deployment id yet
    pending_registration.refresh_from_db()
    assert pending_registration.enabled is False


def test_approval_flags_endpoints_that_are_not_on_the_issuer_host(
    admin_client: Client, pending_registration: LTIRegistration
) -> None:
    """A key set URL on another host is shown for a second look, not blocked."""
    pending_registration.platform_jwks_url = "https://cdn.other-host.example/jwks"
    pending_registration.save()

    html = _approve_post(admin_client, [pending_registration]).content.decode()

    assert "Check these" in html
    assert "https://cdn.other-host.example/jwks" in html


def test_approval_does_not_flag_endpoints_on_the_issuer_host(
    admin_client: Client, pending_registration: LTIRegistration
) -> None:
    """Same-origin endpoints raise no warning."""
    html = _approve_post(admin_client, [pending_registration]).content.decode()
    assert "Check these" not in html


def test_confirmed_approval_enables_the_registration_without_touching_deployments(
    admin_client: Client, pending_registration: LTIRegistration
) -> None:
    """Approve and enable: enabled flips, deployments stay as the platform returned them."""
    deployments_before = list(pending_registration.deployments.values_list("pk", flat=True))

    response = _approve_post(admin_client, [pending_registration], post="yes")

    assert response.status_code == 302
    pending_registration.refresh_from_db()
    assert pending_registration.enabled is True
    assert list(pending_registration.deployments.values_list("pk", flat=True)) == deployments_before


def test_approving_an_already_enabled_registration_is_a_no_op(
    pending_registration: LTIRegistration, admin_user: User
) -> None:
    """approve_registration reports whether it changed anything."""
    assert approve_registration(pending_registration, approved_by=admin_user) is True
    assert approve_registration(pending_registration, approved_by=admin_user) is False


def test_only_staff_can_approve(pending_registration: LTIRegistration) -> None:
    """The service itself refuses a non-staff approver."""
    student = User.objects.create_user(email="student@campus.edu")

    with pytest.raises(PermissionDenied):
        approve_registration(pending_registration, approved_by=student)
    pending_registration.refresh_from_db()
    assert pending_registration.enabled is False


def test_a_registration_cannot_launch_until_it_is_approved(
    admin_client: Client, client: Client, pending_registration: LTIRegistration
) -> None:
    """Login initiation refuses a disabled dynamic registration, and works once approved."""
    login_query = {
        "iss": pending_registration.issuer,
        "client_id": pending_registration.client_id,
        "login_hint": "hint",
        "lti_message_hint": "message",
        "target_link_uri": "http://testserver/lti/launch/",
    }
    assert client.get("/lti/login/", login_query).status_code == 400

    _approve_post(admin_client, [pending_registration], post="yes")

    approved = client.get("/lti/login/", login_query)
    assert approved.status_code == 302
    assert approved["Location"].startswith(pending_registration.auth_login_url)


@pytest.mark.parametrize("key", ["jwks_uri", "authorization_endpoint", "token_endpoint"])
def test_stored_platform_endpoints_must_be_on_public_hosts(
    moodle: FakePlatform, token: str, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    """An invited platform cannot aim a stored endpoint (fetched at launch) at an internal host."""
    moodle.fixture.config[key] = "https://internal.corp.example/x"

    def resolve(host: str, port: int) -> list[str]:
        if host == "internal.corp.example":
            raise GuardError(http_guard.REASON_HOST_REFUSED)
        return ["93.184.216.34"]

    monkeypatch.setattr("engage.lti.registration.resolve_pinned", resolve)
    assert code_of(moodle, token) == "config_invalid"
    assert not LTIRegistration.objects.exists()


def test_stored_endpoints_may_live_on_another_public_host_than_the_issuer(
    moodle: FakePlatform, token: str
) -> None:
    """Canvas-style platforms serve the JWKS from another host, which stays acceptable."""
    moodle.fixture.config["jwks_uri"] = "https://cdn.other-host.example/jwks"
    assert go(moodle, token).platform_jwks_url == "https://cdn.other-host.example/jwks"


def test_stored_endpoints_may_be_private_under_the_dev_override(
    moodle: FakePlatform, token: str, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The moodle-docker override (DEBUG only) keeps working for the stored endpoints."""
    settings.DEBUG = True
    settings.ENGAGE_DR_ALLOW_PRIVATE_HOSTS = True
    monkeypatch.setattr(
        "engage.lti.registration.resolve_pinned",
        mock.Mock(side_effect=GuardError(http_guard.REASON_HOST_REFUSED)),
    )
    assert go(moodle, token).source == "dynamic"


def test_provider_bound_invite_rejects_mismatched_issuer_before_post(
    moodle: FakePlatform, staff: User
) -> None:
    """An invite bound to one site refuses registration from another issuer before POST."""
    provider = LoginProvider.objects.create(
        kind="moodle",
        name="Prod LMS",
        client_id="c",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url="https://prod.example.edu",
    )
    _, bound_token = create_registration_invite(staff, login_provider=provider)

    assert code_of(moodle, bound_token) == "issuer_mismatch"
    assert moodle.posts == []
    assert_nothing_registered_and_invite_reusable(bound_token)


def test_subdirectory_issuer_accepts_under_site_and_rejects_sibling_or_root(
    monkeypatch: pytest.MonkeyPatch, staff: User
) -> None:
    """Subdirectory issuers accept endpoints under their path and reject sibling or root URLs."""
    sub_root = "https://lms.example.edu/moodle"
    platform = FakePlatform(fixture("moodle"))
    platform.fixture.config = json.loads(
        json.dumps(platform.fixture.config).replace("https://lms.example.edu", sub_root)
    )
    platform.fixture.config_url = f"{sub_root}/mod/lti/openid-configuration.php"
    monkeypatch.setattr("engage.lti.registration.guarded_request", platform)

    _, ok_token = create_registration_invite(staff)
    reg = go(platform, ok_token)
    assert reg.issuer == sub_root

    platform.calls.clear()
    _, sibling_token = create_registration_invite(staff)
    platform.fixture.config["registration_endpoint"] = (
        "https://lms.example.edu/other/mod/lti/openid-registration.php"
    )
    assert code_of(platform, sibling_token) == "issuer_mismatch"
    assert platform.posts == []
    assert find_valid_invite(sibling_token) is not None

    platform.calls.clear()
    _, root_config_token = create_registration_invite(staff)
    platform.fixture.config["registration_endpoint"] = f"{sub_root}/mod/lti/openid-registration.php"
    platform.fixture.config_url = "https://lms.example.edu/mod/lti/openid-configuration.php"
    assert code_of(platform, root_config_token) == "issuer_mismatch"
    assert platform.posts == []


def test_approval_confirmation_shows_provider_url_and_warns_on_mismatch(
    admin_client: Client, pending_registration: LTIRegistration
) -> None:
    """Approval preview renders the paired provider's base_url and warns when it differs."""
    provider = LoginProvider.objects.create(
        kind="moodle",
        name="Other LMS",
        client_id="c",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url="https://other.example.edu",
    )
    pending_registration.login_provider = provider
    pending_registration.save(update_fields=["login_provider"])

    html = _approve_post(admin_client, [pending_registration]).content.decode()
    assert f"<code>{provider.base_url}</code>" in html
    assert "Warning:" in html
    assert "login provider address does not match the issuer." in html


def test_approval_confirmation_does_not_warn_for_canvas_shared_issuer(
    admin_client: Client, pending_registration: LTIRegistration
) -> None:
    """Approval preview recognizes a Canvas institution provider with the shared issuer."""
    provider = LoginProvider.objects.create(
        kind="canvas",
        name="Campus Canvas",
        client_id="canvas-client",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url="https://school.instructure.com",
    )
    pending_registration.issuer = "https://canvas.instructure.com"
    pending_registration.login_provider = provider
    pending_registration.save(update_fields=["issuer", "login_provider"])

    html = _approve_post(admin_client, [pending_registration]).content.decode()

    assert f"<code>{provider.base_url}</code>" in html
    assert "login provider address does not match the issuer." not in html


def test_approval_confirmation_shows_same_issuer_and_supersede_flow(
    admin_client: Client, pending_registration: LTIRegistration
) -> None:
    """Approval preview shows existing same-issuer registrations and supersede moves state."""
    from django.test import override_settings

    from engage.accounts.models import User as AccountUser
    from engage.connectors.models import Connector
    from engage.lti.models import LTIIdentity
    from engage.secret_store import encrypt, generate_key

    provider = LoginProvider.objects.create(
        kind="moodle",
        name="Campus Moodle",
        client_id="c",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url=pending_registration.issuer,
    )
    old_reg = LTIRegistration.objects.create(
        issuer=f"{pending_registration.issuer}/",
        client_id="old-client-id",
        auth_login_url=pending_registration.auth_login_url,
        auth_token_url=pending_registration.auth_token_url,
        platform_jwks_url=pending_registration.platform_jwks_url,
        login_provider=provider,
        enabled=True,
        source=LTIRegistration.Source.DYNAMIC,
    )
    with override_settings(ENGAGE_SECRETS_KEYS=(generate_key(),)):
        connector = Connector.objects.create(
            kind=Connector.Kind.MOODLE,
            name="Campus Moodle",
            base_url=pending_registration.issuer,
            registration=old_reg,
            login_provider=provider,
            client_secret_encrypted=encrypt("ws-tok"),
        )
    learner = AccountUser.objects.create_user(email="learner@campus.edu")
    identity = LTIIdentity.objects.create(registration=old_reg, subject="sub-1", user=learner)

    preview = _approve_post(admin_client, [pending_registration])
    html = preview.content.decode()
    assert preview.status_code == 200
    assert old_reg.client_id in html
    assert "enabled" in html
    assert "1 connector(s)" in html
    assert "1 identity(ies)" in html
    assert 'id="id_supersede_same_issuer"' in html
    assert "checked" in html

    # Confirming without supersede_same_issuer leaves old_reg enabled and keeps connector on it.
    other_pending = LTIRegistration.objects.create(
        issuer=pending_registration.issuer,
        client_id="pending-no-supersede",
        auth_login_url=pending_registration.auth_login_url,
        auth_token_url=pending_registration.auth_token_url,
        platform_jwks_url=pending_registration.platform_jwks_url,
        enabled=False,
        source=LTIRegistration.Source.DYNAMIC,
    )
    res_no_sup = _approve_post(admin_client, [other_pending], post="yes")
    assert res_no_sup.status_code == 302
    old_reg.refresh_from_db()
    other_pending.refresh_from_db()
    connector.refresh_from_db()
    assert old_reg.enabled is True
    assert other_pending.enabled is True
    assert connector.registration == old_reg

    # Confirming with supersede_same_issuer=yes disables old registrations and moves assets.
    res_sup = _approve_post(
        admin_client, [pending_registration], post="yes", supersede_same_issuer="yes"
    )
    assert res_sup.status_code == 302
    old_reg.refresh_from_db()
    other_pending.refresh_from_db()
    pending_registration.refresh_from_db()
    connector.refresh_from_db()
    identity.refresh_from_db()
    assert old_reg.enabled is False
    assert other_pending.enabled is False
    assert pending_registration.enabled is True
    assert pending_registration.login_provider == provider
    assert connector.registration == pending_registration
    assert identity.registration == pending_registration


def test_approval_refuses_two_pending_same_issuer_when_superseding(
    admin_client: Client, pending_registration: LTIRegistration
) -> None:
    """Confirming two pending registrations for the same issuer with supersede warns and stops."""
    second_pending = LTIRegistration.objects.create(
        issuer=f"{pending_registration.issuer}/",
        client_id="second-pending",
        auth_login_url=pending_registration.auth_login_url,
        auth_token_url=pending_registration.auth_token_url,
        platform_jwks_url=pending_registration.platform_jwks_url,
        enabled=False,
        source=LTIRegistration.Source.DYNAMIC,
    )

    response = admin_client.post(
        reverse("admin:lti_ltiregistration_changelist"),
        {
            "action": "approve_and_enable",
            "_selected_action": [str(pending_registration.pk), str(second_pending.pk)],
            "post": "yes",
            "supersede_same_issuer": "yes",
        },
        follow=True,
    )

    assert response.status_code == 200
    assert (
        "Select only one pending registration per issuer when superseding previous registrations."
        in response.content.decode()
    )
    pending_registration.refresh_from_db()
    second_pending.refresh_from_db()
    assert pending_registration.enabled is False
    assert second_pending.enabled is False


def test_approval_allows_batch_pending_canvas_shared_issuer_registrations(
    admin_client: Client,
) -> None:
    """Batch admin approval of distinct or ambiguous Canvas shared-issuer registrations succeeds."""
    tenant_a = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="batch-canvas-a",
        auth_login_url="https://tenant-a.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://tenant-a.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        enabled=False,
        source=LTIRegistration.Source.DYNAMIC,
    )
    tenant_b = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="batch-canvas-b",
        auth_login_url="https://tenant-b.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://tenant-b.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        enabled=False,
        source=LTIRegistration.Source.DYNAMIC,
    )
    ambiguous_1 = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="batch-canvas-shared-1",
        auth_login_url="https://sso.canvaslms.com/api/lti/authorize_redirect",
        auth_token_url="https://sso.canvaslms.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        enabled=False,
        source=LTIRegistration.Source.DYNAMIC,
    )
    ambiguous_2 = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="batch-canvas-shared-2",
        auth_login_url="https://sso.canvaslms.com/api/lti/authorize_redirect",
        auth_token_url="https://sso.canvaslms.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        enabled=False,
        source=LTIRegistration.Source.DYNAMIC,
    )

    response = _approve_post(
        admin_client,
        [tenant_a, tenant_b, ambiguous_1, ambiguous_2],
        post="yes",
        supersede_same_issuer="yes",
    )

    assert response.status_code == 302
    for reg in (tenant_a, tenant_b, ambiguous_1, ambiguous_2):
        reg.refresh_from_db()
        assert reg.enabled is True

    # Selecting two pending registrations for the *same* concrete Canvas tenant still warns.
    same_a_1 = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="same-canvas-a1",
        auth_login_url="https://same-school.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://same-school.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        enabled=False,
        source=LTIRegistration.Source.DYNAMIC,
    )
    same_a_2 = LTIRegistration.objects.create(
        issuer="https://canvas.instructure.com",
        client_id="same-canvas-a2",
        auth_login_url="https://same-school.instructure.com/api/lti/authorize_redirect",
        auth_token_url="https://same-school.instructure.com/login/oauth2/token",
        platform_jwks_url="https://canvas.instructure.com/api/lti/security/jwks",
        enabled=False,
        source=LTIRegistration.Source.DYNAMIC,
    )
    refused = admin_client.post(
        reverse("admin:lti_ltiregistration_changelist"),
        {
            "action": "approve_and_enable",
            "_selected_action": [str(same_a_1.pk), str(same_a_2.pk)],
            "post": "yes",
            "supersede_same_issuer": "yes",
        },
        follow=True,
    )
    assert (
        "Select only one pending registration per issuer when superseding previous registrations."
        in refused.content.decode()
    )
    same_a_1.refresh_from_db()
    same_a_2.refresh_from_db()
    assert same_a_1.enabled is False
    assert same_a_2.enabled is False


def test_supersede_prioritizes_enabled_registration_over_older_disabled_uuid(
    staff: User,
) -> None:
    """Superseding inherits the enabled registration's provider and identity regardless of UUID."""
    issuer = "https://lms.example.edu"
    stale_user = User.objects.create_user(email="stale@campus.edu")
    real_user = User.objects.create_user(email="real@campus.edu")

    p0 = LoginProvider.objects.create(
        kind="moodle",
        name="Obsolete Moodle",
        client_id="p0-client",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url=issuer,
        enabled=False,
    )
    p1 = LoginProvider.objects.create(
        kind="moodle",
        name="Active Moodle",
        client_id="p1-client",
        client_secret_env="ENGAGE_TEST_SECRET",
        base_url=issuer,
        enabled=True,
    )

    r0 = LTIRegistration.objects.create(
        pk=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        issuer=issuer,
        client_id="stale-client",
        auth_login_url=f"{issuer}/mod/lti/auth.php",
        auth_token_url=f"{issuer}/mod/lti/token.php",
        platform_jwks_url=f"{issuer}/mod/lti/certs.php",
        login_provider=p0,
        enabled=False,
        source=LTIRegistration.Source.DYNAMIC,
    )
    r1 = LTIRegistration.objects.create(
        pk=uuid.UUID("ffffffff-ffff-ffff-ffff-ffffffffffff"),
        issuer=issuer,
        client_id="active-client",
        auth_login_url=f"{issuer}/mod/lti/auth.php",
        auth_token_url=f"{issuer}/mod/lti/token.php",
        platform_jwks_url=f"{issuer}/mod/lti/certs.php",
        login_provider=p1,
        enabled=True,
        source=LTIRegistration.Source.DYNAMIC,
    )
    LTIIdentity.objects.create(registration=r0, subject="4", user=stale_user)
    LTIIdentity.objects.create(registration=r1, subject="4", user=real_user)

    r2 = LTIRegistration.objects.create(
        issuer=issuer,
        client_id="new-client",
        auth_login_url=f"{issuer}/mod/lti/auth.php",
        auth_token_url=f"{issuer}/mod/lti/token.php",
        platform_jwks_url=f"{issuer}/mod/lti/certs.php",
        enabled=False,
        source=LTIRegistration.Source.DYNAMIC,
    )

    assert approve_registration(r2, approved_by=staff, supersede_same_issuer=True) is True

    r0.refresh_from_db()
    r1.refresh_from_db()
    r2.refresh_from_db()
    assert r0.enabled is False
    assert r1.enabled is False
    assert r2.enabled is True
    assert r2.login_provider == p1
    assert LTIIdentity.objects.get(registration=r2, subject="4").user == real_user
    assert LTIIdentity.objects.get(registration=r0, subject="4").user == stale_user


def test_build_registration_request_negotiates_scopes_with_backward_compatible_default() -> None:
    """Single-arg calls stay empty; scopes_supported requests the ordered desired intersection."""
    assert build_registration_request(PUBLIC)["scope"] == ""
    assert (
        build_registration_request(
            PUBLIC,
            scopes_supported=[
                "openid",
                "https://purl.imsglobal.org/spec/lti-ags/scope/result.readonly",
                "https://purl.imsglobal.org/spec/lti-ags/scope/score",
                "https://purl.imsglobal.org/spec/lti-nrps/scope/contextmembership.readonly",
            ],
        )["scope"]
        == "https://purl.imsglobal.org/spec/lti-nrps/scope/contextmembership.readonly "
        "https://purl.imsglobal.org/spec/lti-ags/scope/score"
    )
    assert build_registration_request(PUBLIC, scopes_supported=["openid"])["scope"] == ""
    assert build_registration_request(PUBLIC, scopes_supported=[])["scope"] == ""


def test_dynamic_registration_scope_negotiation_across_platform_configurations(
    monkeypatch: pytest.MonkeyPatch, staff: User
) -> None:
    """_post_registration passes parsed scopes_supported for full, partial, openid, and omitted."""
    # Full Moodle advertisement excludes result.readonly and basicoutcome/toolsetting
    full_fake = FakePlatform(fixture("moodle"))
    monkeypatch.setattr("engage.lti.registration.guarded_request", full_fake)
    _, t1 = create_registration_invite(staff)
    go(full_fake, t1)
    assert full_fake.posts[0].body is not None
    assert full_fake.posts[0].body["scope"] == " ".join(LTI_ADVANTAGE_DESIRED_SCOPES)
    assert "result.readonly" not in full_fake.posts[0].body["scope"]

    # Partial platform advertisement (only NRPS + AGS score)
    partial_fixture = fixture("moodle")
    partial_fixture.config["scopes_supported"] = [
        "https://purl.imsglobal.org/spec/lti-ags/scope/score",
        "https://purl.imsglobal.org/spec/lti-nrps/scope/contextmembership.readonly",
    ]
    partial_fixture.reply["client_id"] = "partial-client"
    partial_fake = FakePlatform(partial_fixture)
    monkeypatch.setattr("engage.lti.registration.guarded_request", partial_fake)
    _, t2 = create_registration_invite(staff)
    go(partial_fake, t2)
    assert partial_fake.posts[0].body is not None
    assert partial_fake.posts[0].body["scope"] == (
        "https://purl.imsglobal.org/spec/lti-nrps/scope/contextmembership.readonly "
        "https://purl.imsglobal.org/spec/lti-ags/scope/score"
    )

    # Canvas-style ["openid"] only -> ""
    canvas_fake = FakePlatform(fixture("canvas"))
    monkeypatch.setattr("engage.lti.registration.guarded_request", canvas_fake)
    _, t3 = create_registration_invite(staff)
    go(canvas_fake, t3)
    assert canvas_fake.posts[0].body is not None
    assert canvas_fake.posts[0].body["scope"] == ""

    # Omitted scopes_supported in OpenID configuration -> None -> ""
    omitted_fixture = fixture("moodle")
    omitted_fixture.config.pop("scopes_supported", None)
    omitted_fixture.reply["client_id"] = "omitted-client"
    omitted_fake = FakePlatform(omitted_fixture)
    monkeypatch.setattr("engage.lti.registration.guarded_request", omitted_fake)
    _, t4 = create_registration_invite(staff)
    go(omitted_fake, t4)
    assert omitted_fake.posts[0].body is not None
    assert omitted_fake.posts[0].body["scope"] == ""
    parsed = validate_platform_configuration(omitted_fixture.config, omitted_fixture.config_url)
    assert parsed.scopes_supported is None


def test_approve_and_enable_confirmation_and_nrps_auto_mirror_flag(
    admin_client: Client,
    pending_registration: LTIRegistration,
) -> None:
    """GET shows NRPS auto-mirror checkbox; POST honors checked, unchecked, and legacy requests."""
    get_res = _approve_post(admin_client, [pending_registration])
    assert get_res.status_code == 200
    body = get_res.content.decode()
    assert 'name="nrps_auto_mirror_present" value="1"' in body
    assert 'id="id_nrps_auto_mirror"' in body
    assert "LTI NRPS 2.0" in body
    assert "checked" in body

    # Unchecked POST sets nrps_auto_mirror=False
    unchecked_res = _approve_post(
        admin_client,
        [pending_registration],
        post="yes",
        nrps_auto_mirror_present="1",
    )
    assert unchecked_res.status_code == 302
    pending_registration.refresh_from_db()
    assert pending_registration.enabled is True
    assert pending_registration.nrps_auto_mirror is False

    # Checked POST sets nrps_auto_mirror=True even if previously False
    second = LTIRegistration.objects.create(
        issuer="https://nrps-checked.example.edu",
        client_id="client-checked",
        auth_login_url="https://nrps-checked.example.edu/auth",
        auth_token_url="https://nrps-checked.example.edu/token",
        platform_jwks_url="https://nrps-checked.example.edu/jwks",
        enabled=False,
        nrps_auto_mirror=False,
        source=LTIRegistration.Source.DYNAMIC,
    )
    checked_res = _approve_post(
        admin_client,
        [second],
        post="yes",
        nrps_auto_mirror_present="1",
        nrps_auto_mirror="yes",
    )
    assert checked_res.status_code == 302
    second.refresh_from_db()
    assert second.enabled is True
    assert second.nrps_auto_mirror is True

    # Legacy POST without nrps_auto_mirror_present preserves existing nrps_auto_mirror
    legacy = LTIRegistration.objects.create(
        issuer="https://nrps-legacy.example.edu",
        client_id="client-legacy",
        auth_login_url="https://nrps-legacy.example.edu/auth",
        auth_token_url="https://nrps-legacy.example.edu/token",
        platform_jwks_url="https://nrps-legacy.example.edu/jwks",
        enabled=False,
        nrps_auto_mirror=False,
        source=LTIRegistration.Source.DYNAMIC,
    )
    legacy_res = _approve_post(admin_client, [legacy], post="yes")
    assert legacy_res.status_code == 302
    legacy.refresh_from_db()
    assert legacy.enabled is True
    assert legacy.nrps_auto_mirror is False


def test_approve_and_enable_supersede_with_unchecked_nrps_auto_mirror(
    admin_client: Client,
) -> None:
    """approve_and_enable applies supersede_same_issuer and unchecked nrps_auto_mirror together."""
    existing = LTIRegistration.objects.create(
        issuer="https://combo.example.edu",
        client_id="old-combo-client",
        auth_login_url="https://combo.example.edu/auth",
        auth_token_url="https://combo.example.edu/token",
        platform_jwks_url="https://combo.example.edu/jwks",
        enabled=True,
    )
    pending = LTIRegistration.objects.create(
        issuer="https://combo.example.edu",
        client_id="new-combo-client",
        auth_login_url="https://combo.example.edu/auth",
        auth_token_url="https://combo.example.edu/token",
        platform_jwks_url="https://combo.example.edu/jwks",
        enabled=False,
        nrps_auto_mirror=True,
        source=LTIRegistration.Source.DYNAMIC,
    )

    response = _approve_post(
        admin_client,
        [pending],
        post="yes",
        supersede_same_issuer="yes",
        nrps_auto_mirror_present="1",
    )

    assert response.status_code == 302
    existing.refresh_from_db()
    pending.refresh_from_db()
    assert existing.enabled is False
    assert pending.enabled is True
    assert pending.nrps_auto_mirror is False
