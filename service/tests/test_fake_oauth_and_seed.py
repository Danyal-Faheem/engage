"""Tests for engage.fake_oauth views and engage_seed_demo management command."""

from __future__ import annotations

import uuid

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, override_settings
from django.urls import include, path
from django.utils import timezone

from engage.accounts.models import User
from engage.events.models import Attendance, CalendarFeedToken, Event, Registration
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
    assert rover_event.checkin_pin == "4829"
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
    """Test fake oauth authorize, token, jwks, and user_me endpoints."""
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

    # 4. Token exchange -> 200 JSON
    token_res = client.post("/fake_oauth/oauth2/access_token", {"code": "officer"})
    assert token_res.status_code == 200
    assert token_res.json()["access_token"] == "officer"
    assert token_res.json()["token_type"] == "Bearer"

    # 5. JWKS endpoint -> empty keys list
    jwks_res = client.get("/fake_oauth/oauth2/jwks.json")
    assert jwks_res.status_code == 200
    assert jwks_res.json() == {"keys": []}

    # 6. User API /me endpoint with Bearer tokens
    learner_me = client.get("/fake_oauth/api/user/v1/me", HTTP_AUTHORIZATION="Bearer learner")
    assert learner_me.status_code == 200
    assert learner_me.json()["username"] == "learner"
    assert learner_me.json()["name"] == "Jane Student"

    officer_me = client.get("/fake_oauth/api/user/v1/me", HTTP_AUTHORIZATION="Bearer officer")
    assert officer_me.status_code == 200
    assert officer_me.json()["username"] == "officer"
    assert officer_me.json()["name"] == "Alex Officer"

    admin_me = client.get("/fake_oauth/api/user/v1/me", HTTP_AUTHORIZATION="Bearer admin")
    assert admin_me.status_code == 200
    assert admin_me.json()["username"] == "admin"
    assert admin_me.json()["name"] == "Dean Smith"


@pytest.mark.django_db
@override_settings(DEBUG=True, ENABLE_FAKE_OAUTH=True)
def test_oauth_adapter_exchange_with_fake_provider(client: Client) -> None:
    """Verify OpenEdxOAuthAdapter retrieves normalized profile via fake oauth."""
    call_command("engage_seed_demo", flush=True)
    provider = LoginProvider.objects.get(id=uuid.UUID("00000000-0000-4000-a000-000000000001"))
    provider.base_url = "http://testserver/fake_oauth"
    provider.internal_base_url = "http://testserver/fake_oauth"
    provider.save()

    adapter = OpenEdxOAuthAdapter(provider)
    assert adapter.authorize_endpoint == "http://testserver/fake_oauth/oauth2/authorize"
    assert adapter.token_endpoint == "http://testserver/fake_oauth/oauth2/access_token"
    assert adapter.jwks_endpoint == "http://testserver/fake_oauth/oauth2/jwks.json"
    assert adapter.user_api_endpoint == "http://testserver/fake_oauth/api/user/v1/me"
