"""Tests for engage.fake_oauth views and engage_seed_demo management command."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit

import jwt
import pytest
import requests
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, override_settings
from django.urls import include, path
from django.utils import timezone

from engage.accounts.models import User
from engage.events.models import Attendance, CalendarFeedToken, Event, Registration
from engage.identity.adapters.base import Profile
from engage.identity.adapters.openedx import OpenEdxOAuthAdapter
from engage.identity.models import LoginProvider
from engage.organizations.models import Membership, Organization

# The fake provider is opt-in and its routes are fixed at URLconf import time, so these
# tests mount it on their own URLconf instead of depending on ENGAGE_TEST_FAKE_OAUTH.
urlpatterns = [
    path("fake_oauth/", include("engage.fake_oauth.urls", namespace="fake_oauth")),
]


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_engage_seed_demo_command_idempotence() -> None:
    """Verify engage_seed_demo seeds the database properly and is idempotent."""
    call_command("engage_seed_demo", flush=True)

    # Validate Users
    learner = User.objects.get(email="learner@campus.edu")
    officer = User.objects.get(email="officer@campus.edu")
    admin = User.objects.get(email="admin@campus.edu")

    assert learner.display_name == "Jane Student"
    assert learner.is_staff is False
    assert officer.display_name == "Alex Officer"
    assert officer.is_staff is False
    assert admin.display_name == "Dean Smith"
    assert admin.is_staff is True
    assert admin.is_superuser is True

    # Validate LoginProvider
    provider = LoginProvider.objects.get(id=uuid.UUID("00000000-0000-4000-a000-000000000001"))
    assert provider.name == "Campus edX"
    assert provider.kind == "openedx"
    assert provider.enabled is True

    # Validate Clubs
    robotics = Organization.objects.get(slug="robotics-society")
    assert robotics.membership_policy == Organization.MembershipPolicy.OPEN
    culinary = Organization.objects.get(slug="culinary-guild")
    assert culinary.membership_policy == Organization.MembershipPolicy.APPROVAL

    officer_robotics_membership = Membership.objects.get(organization=robotics, user=officer)
    assert officer_robotics_membership.role == Membership.Role.OFFICER
    assert officer_robotics_membership.state == Membership.State.ACTIVE

    # Validate Events
    rover_event = Event.objects.get(organization=robotics, title="Autonomous Rover Showcase")
    assert rover_event.checkin_pin == "482913"
    reg1 = Registration.objects.get(event=rover_event, user=learner)
    assert reg1.status == Registration.Status.REGISTERED
    assert not Attendance.objects.filter(registration=reg1).exists()

    past_event = Event.objects.get(organization=robotics, title="ROS2 Navigation Workshop")
    reg3 = Registration.objects.get(event=past_event, user=learner)
    att3 = Attendance.objects.get(registration=reg3)
    assert att3.checked_in_at is not None

    # Validate Calendar Feed Token
    assert CalendarFeedToken.objects.filter(user=learner, revoked_at__isnull=True).exists()

    # Verify idempotency by calling command again without error
    call_command("engage_seed_demo")


@pytest.mark.django_db
@override_settings(DEBUG=True)
@pytest.mark.parametrize("flush", [False, True])
def test_engage_seed_demo_refuses_without_debug(flush: bool) -> None:
    """Verify engage_seed_demo neither seeds nor flushes when DEBUG is off."""
    call_command("engage_seed_demo", flush=True)
    learner = User.objects.get(email="learner@campus.edu")
    upcoming = Event.objects.get(title="Future of AI in Space Robotics")
    registration = Registration.objects.create(
        event=upcoming, user=learner, status=Registration.Status.REGISTERED
    )

    with override_settings(DEBUG=False), pytest.raises(CommandError, match="DJANGO_DEBUG"):
        call_command("engage_seed_demo", flush=flush)

    assert Registration.objects.filter(pk=registration.pk).exists()


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_engage_seed_demo_without_flush_keeps_existing_rows() -> None:
    """Verify re-seeding without --flush leaves existing registrations and attendance alone."""
    call_command("engage_seed_demo", flush=True)
    learner = User.objects.get(email="learner@campus.edu")
    officer = User.objects.get(email="officer@campus.edu")
    upcoming = Event.objects.get(title="Future of AI in Space Robotics")
    upcoming_registration = Registration.objects.create(
        event=upcoming, user=learner, status=Registration.Status.REGISTERED
    )
    rover_registration = Registration.objects.get(
        event__title="Autonomous Rover Showcase", user=learner
    )
    attendance = Attendance.objects.create(
        registration=rover_registration, checked_in_at=timezone.now(), checked_in_by=officer
    )

    call_command("engage_seed_demo")

    assert Registration.objects.filter(pk=upcoming_registration.pk).exists()
    assert Attendance.objects.filter(pk=attendance.pk).exists()


@pytest.mark.django_db
@override_settings(DEBUG=True, ROOT_URLCONF=__name__)
def test_fake_oauth_views(client: Client) -> None:
    """Test fake oauth endpoints mirror the Open edX shapes the adapter depends on."""
    # 1. Authorize with user param -> 302 redirect
    auth_res = client.get(
        "/fake_oauth/oauth2/authorize"
        "?client_id=fake-client-id&redirect_uri=http://testserver/callback"
        "&state=test-state&user=learner"
    )
    assert auth_res.status_code == 302
    assert "code=learner" in auth_res.headers["Location"]
    assert "state=test-state" in auth_res.headers["Location"]

    # 2. Authorize with error param -> 302 redirect
    err_res = client.get(
        "/fake_oauth/oauth2/authorize"
        "?client_id=fake-client-id&redirect_uri=http://testserver/callback"
        "&state=test-state&error=access_denied"
    )
    assert err_res.status_code == 302
    assert "error=access_denied" in err_res.headers["Location"]
    assert "state=test-state" in err_res.headers["Location"]

    # 3. Authorize without user/error -> 200 OK rendering interactive HTML
    page_res = client.get(
        "/fake_oauth/oauth2/authorize"
        "?client_id=fake-client-id&redirect_uri=http://testserver/callback"
        "&state=test-state"
    )
    assert page_res.status_code == 200
    assert "Sign In as Learner" in page_res.content.decode("utf-8")
    assert "Sign In as Officer" in page_res.content.decode("utf-8")
    assert "Deny Authorization" in page_res.content.decode("utf-8")

    # 4. Token exchange without token_type -> opaque Bearer token equal to the code
    token_res = client.post("/fake_oauth/oauth2/access_token", {"code": "officer"})
    assert token_res.status_code == 200
    assert token_res.json()["access_token"] == "officer"
    assert token_res.json()["token_type"] == "Bearer"

    # 5. JWKS lives at the LMS path /auth/jwks.json (the LMS 404s on /oauth2/jwks.json)
    jwks_res = client.get("/fake_oauth/auth/jwks.json")
    assert jwks_res.status_code == 200
    (key,) = jwks_res.json()["keys"]
    assert key["alg"] == "RS512"
    assert "d" not in key  # public half only
    assert client.get("/fake_oauth/oauth2/jwks.json").status_code == 404

    # 6. token_type=jwt -> RS512 JWT whose claims match what the LMS emits
    jwt_res = client.post(
        "/fake_oauth/oauth2/access_token", {"code": "officer", "token_type": "jwt"}
    )
    assert jwt_res.status_code == 200
    assert jwt_res.json()["token_type"] == "JWT"
    jwt_token = jwt_res.json()["access_token"]
    public_key = jwt.PyJWKSet.from_dict(jwks_res.json()).keys[0].key
    claims = jwt.decode(jwt_token, public_key, algorithms=["RS512"], options={"verify_aud": False})
    assert claims["iss"] == "http://testserver/fake_oauth/oauth2"
    assert claims["aud"] == "openedx"
    assert claims["preferred_username"] == "officer"
    assert claims["user_id"] == 2
    assert claims["email"] == "officer@campus.edu"
    assert claims["name"] == "Alex Officer"

    # 7. /me returns only the username, for both schemes
    learner_me = client.get("/fake_oauth/api/user/v1/me", HTTP_AUTHORIZATION="Bearer learner")
    assert learner_me.status_code == 200
    assert learner_me.json() == {"username": "learner"}

    officer_me = client.get("/fake_oauth/api/user/v1/me", HTTP_AUTHORIZATION=f"JWT {jwt_token}")
    assert officer_me.json() == {"username": "officer"}

    # Bearer is not valid for a JWT, and vice versa; unknown credentials are rejected.
    assert (
        client.get(
            "/fake_oauth/api/user/v1/me", HTTP_AUTHORIZATION=f"Bearer {jwt_token}"
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/fake_oauth/api/user/v1/me", HTTP_AUTHORIZATION="JWT forged.token.value"
        ).status_code
        == 401
    )
    assert client.get("/fake_oauth/api/user/v1/me").status_code == 401

    # 8. Accounts API returns the fields the adapter reads; unknown users 404
    account_res = client.get(
        "/fake_oauth/api/user/v1/accounts/officer", HTTP_AUTHORIZATION="Bearer officer"
    )
    assert account_res.json() == {
        "id": 2,
        "username": "officer",
        "name": "Alex Officer",
        "email": "officer@campus.edu",
    }
    assert (
        client.get(
            "/fake_oauth/api/user/v1/accounts/nobody", HTTP_AUTHORIZATION="Bearer officer"
        ).status_code
        == 404
    )
    assert client.get("/fake_oauth/api/user/v1/accounts/officer").status_code == 401


def _send_to_test_client(
    client: Client, calls: list[tuple[str, str, str]]
) -> Callable[..., requests.Response]:
    """Return a requests.Session.request replacement that dispatches to the Django test client.

    Args:
        client: Test client bound to the fake provider URLconf.
        calls: Receives (method, path, form body) for each outgoing request, in order.

    Returns:
        Callable with the requests.Session.request signature.
    """

    def request(self: requests.Session, method: str, url: str, **kwargs: Any) -> requests.Response:
        method = method.upper()  # requests.get passes "get"
        path = urlsplit(url).path
        # authlib passes token request fields as a dict; send them as the form body a POST carries.
        body = urlencode(kwargs.get("data") or {})
        calls.append((method, path, body))
        auth = (kwargs.get("headers") or {}).get("Authorization", "")
        if method == "POST":
            response = client.post(
                path,
                data=body,
                content_type="application/x-www-form-urlencoded",
                HTTP_AUTHORIZATION=auth,
            )
        else:
            response = client.get(path, HTTP_AUTHORIZATION=auth)
        out = requests.Response()
        out.status_code = response.status_code
        out._content = response.content
        out.encoding = "utf-8"
        out.url = url
        return out

    return request


def _seed_fake_provider() -> OpenEdxOAuthAdapter:
    """Seed demo data and point the fake Open edX provider at the test server.

    Returns:
        Adapter for the seeded provider.
    """
    call_command("engage_seed_demo", flush=True)
    provider = LoginProvider.objects.get(id=uuid.UUID("00000000-0000-4000-a000-000000000001"))
    provider.base_url = "http://testserver/fake_oauth"
    provider.internal_base_url = "http://testserver/fake_oauth"
    provider.save()
    return OpenEdxOAuthAdapter(provider)


@pytest.mark.django_db
@override_settings(DEBUG=True, ENABLE_FAKE_OAUTH=True, ROOT_URLCONF=__name__)
def test_oauth_adapter_jwt_exchange_through_fake_provider(client: Client) -> None:
    """Verify the adapter sends token_type=jwt, verifies the JWT against JWKS, and skips /me."""
    cache.clear()
    adapter = _seed_fake_provider()
    assert adapter.jwks_endpoint == "http://testserver/fake_oauth/auth/jwks.json"
    assert adapter.user_api_endpoint == "http://testserver/fake_oauth/api/user/v1/me"

    calls: list[tuple[str, str, str]] = []
    with patch.object(requests.Session, "request", new=_send_to_test_client(client, calls)):
        profile = adapter.exchange(
            code="officer",
            code_verifier="verifier",
            redirect_uri="http://testserver/callback",
        )

    assert profile == Profile(
        external_user_id="2",
        username="officer",
        email="officer@campus.edu",
        name="Alex Officer",
    )
    assert [(method, path) for method, path, _ in calls] == [
        ("GET", "/fake_oauth/auth/jwks.json"),
        ("POST", "/fake_oauth/oauth2/access_token"),
    ]
    token_body = calls[1][2]
    assert "token_type=jwt" in token_body
    assert "asymmetric_jwt=true" in token_body


@pytest.mark.django_db
@override_settings(DEBUG=True, ENABLE_FAKE_OAUTH=True, ROOT_URLCONF=__name__)
def test_oauth_adapter_user_api_fallback_through_fake_provider(client: Client) -> None:
    """Verify with no JWKS the adapter reads /me with the JWT scheme, then accounts for the id."""
    cache.clear()
    adapter = _seed_fake_provider()

    calls: list[tuple[str, str, str]] = []
    with (
        patch.object(OpenEdxOAuthAdapter, "_get_jwks", return_value=None),
        patch.object(requests.Session, "request", new=_send_to_test_client(client, calls)),
    ):
        profile = adapter.exchange(
            code="officer",
            code_verifier="verifier",
            redirect_uri="http://testserver/callback",
        )

    assert profile == Profile(
        external_user_id="2",
        username="officer",
        email="officer@campus.edu",
        name="Alex Officer",
    )
    assert [(method, path) for method, path, _ in calls] == [
        ("POST", "/fake_oauth/oauth2/access_token"),
        ("GET", "/fake_oauth/api/user/v1/me"),
        ("GET", "/fake_oauth/api/user/v1/accounts/officer"),
    ]
    # Not verifiable without JWKS, so the request must not ask for an asymmetric token.
    assert "token_type=jwt" in calls[0][2]
    assert "asymmetric_jwt" not in calls[0][2]
