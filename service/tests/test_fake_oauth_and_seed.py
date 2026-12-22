"""Tests for engage.fake_oauth views and engage_seed_demo management command."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import timedelta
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
from rest_framework.test import APIClient

from engage.accounts.management.commands.engage_seed_demo import (
    DEMO_COURSE_KEY,
    DEMO_DEEP_LINK_SESSION_ID,
    DEMO_LMS_URL,
    DEMO_PEERS,
    DEMO_SECOND_COURSE_KEY,
)
from engage.accounts.models import User
from engage.connectors.models import (
    Connector,
    Course,
    CourseGroup,
    Enrollment,
    ExternalUser,
    Program,
)
from engage.connectors.services import course_data_for
from engage.events.models import (
    Attendance,
    CalendarFeedToken,
    ContextEvent,
    Event,
    Registration,
)
from engage.events.services import revealed_checkin_pin, rotate_calendar_feed_token
from engage.identity.adapters.base import Profile
from engage.identity.adapters.openedx import OpenEdxOAuthAdapter
from engage.identity.models import LoginProvider
from engage.lti.models import DeepLinkSession, LTIContext
from engage.media.models import MediaAsset
from engage.organizations.models import (
    Announcement,
    ContextOrganization,
    Membership,
    Organization,
)
from engage.organizations.services import create_organization, post_announcement
from test_api import auth_header_for_user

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
    assert revealed_checkin_pin(rover_event) == "482913"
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
def test_engage_seed_demo_multi_context_course() -> None:
    """Verify multi-context seeding creates DATA101 and rejects the untracked combination."""
    call_command("engage_seed_demo", flush=True, multi_context_course=True)

    course = Course.objects.select_related("connector", "lti_context").get(
        external_id=DEMO_SECOND_COURSE_KEY
    )
    assert course.short_code == "DATA101"
    assert course.tracked
    assert course.lti_context is not None
    assert course.lti_context.context_id == DEMO_SECOND_COURSE_KEY
    assert course.space is not None
    learner = ExternalUser.objects.get(connector=course.connector, external_user_id="1")
    enrollment = Enrollment.objects.get(course=course, external_user=learner)
    assert enrollment.role == Enrollment.Role.LEARNER
    assert enrollment.is_active

    with pytest.raises(
        CommandError,
        match="--multi-context-course cannot be combined with --untracked-course",
    ):
        call_command("engage_seed_demo", multi_context_course=True, untracked_course=True)

    assert Course.objects.filter(pk=course.pk).exists()


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_flush_refuses_when_an_account_was_joined_to_a_demo_one() -> None:
    """The refusal is a message for the operator, not a traceback."""
    call_command("engage_seed_demo", flush=True)
    learner = User.objects.get(email="learner@campus.edu")
    User.objects.create(display_name="Zoe", is_active=False, joined_into=learner)

    with pytest.raises(CommandError, match=r"Flush refused: .*\(User\)"):
        call_command("engage_seed_demo", flush=True)

    assert User.objects.filter(pk=learner.pk).exists()


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_flush_removes_demo_club_updates_and_images_instead_of_refusing() -> None:
    """After e2e runs the club has updates and images. A flush deletes them with the club."""
    call_command("engage_seed_demo", flush=True)
    robotics = Organization.objects.get(slug="robotics-society")
    officer = User.objects.get(email="officer@campus.edu")
    post_announcement(officer, robotics, title="Demo update", body="Hello from the demo.")
    logo = MediaAsset.objects.create(
        kind=MediaAsset.Kind.ORG_LOGO,
        organization=robotics,
        file="demo-logo.png",
        content_type="image/png",
        width=1,
        height=1,
        bytes=1,
        sha256="0" * 64,
        uploaded_by=officer,
    )
    robotics.logo = logo
    robotics.save(update_fields=["logo"])

    call_command("engage_seed_demo", flush=True)

    assert not Announcement.objects.filter(title="Demo update").exists()
    assert not MediaAsset.objects.filter(pk=logo.pk).exists()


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
    assert "Sign In as Instructor" in page_res.content.decode("utf-8")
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


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_engage_seed_demo_links_course_space_and_recommendations() -> None:
    """The demo course reaches the app through real linking, reconcile and recommendations."""
    call_command("engage_seed_demo", flush=True)
    learner = User.objects.get(email="learner@campus.edu")
    instructor = User.objects.get(email="instructor@campus.edu")
    peers = list(User.objects.filter(email__in=[email for _, email, _, _ in DEMO_PEERS]))

    course = Course.objects.get(external_id=DEMO_COURSE_KEY)
    space = course.space
    assert space is not None
    assert space.kind == Organization.Kind.COURSE_SPACE
    assert course.lti_context is not None
    assert course.lti_context.label == DEMO_COURSE_KEY
    assert (
        ExternalUser.objects.get(connector=course.connector, external_user_id="1").user == learner
    )

    assert Membership.objects.get(organization=space, user=learner).role == Membership.Role.MEMBER
    assert Membership.objects.get(organization=space, user=instructor).role == (
        Membership.Role.OFFICER
    )
    assert Membership.objects.filter(
        organization=space, user__in=peers, state=Membership.State.ACTIVE
    ).count() == len(DEMO_PEERS)
    assert Event.objects.get(organization=space).audience == Event.Audience.MEMBER

    cohort = CourseGroup.objects.get(course=course, kind=CourseGroup.Kind.COHORT)
    assert cohort.space is not None
    assert Membership.objects.filter(
        organization=cohort.space, user=learner, state=Membership.State.ACTIVE
    ).exists()
    assert not Membership.objects.filter(organization=cohort.space, user=instructor).exists()

    session = DeepLinkSession.objects.get(id=DEMO_DEEP_LINK_SESSION_ID)
    assert session.user == instructor
    assert session.consumed_at is None
    assert session.expires_at > timezone.now() + timedelta(days=29)

    assert [row["title"] for row in course_data_for(learner)] == ["Intro to Robotics"]
    res = APIClient().get("/api/v1/me/recommendations/", **auth_header_for_user(learner))
    assert res.status_code == 200
    assert [
        (item["organization"]["slug"], item["peer_bucket"], item["reason"]) for item in res.json()
    ] == [("robotics-society", "3+", "course")]


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_engage_seed_demo_reruns_keep_one_copy_of_the_demo_course() -> None:
    """Re-seeding and flushing again never duplicates the connector, course, spaces or session."""
    call_command("engage_seed_demo", flush=True)
    call_command("engage_seed_demo")
    call_command("engage_seed_demo", flush=True)

    assert Connector.objects.filter(base_url=DEMO_LMS_URL).count() == 1
    assert Course.objects.filter(external_id=DEMO_COURSE_KEY).count() == 1
    assert LTIContext.objects.filter(context_id=DEMO_COURSE_KEY).count() == 1
    assert DeepLinkSession.objects.count() == 1
    assert Organization.objects.filter(kind=Organization.Kind.COURSE_SPACE).count() == 2
    # Course space: learner, instructor and four classmates. Cohort space: learner and four.
    assert (
        Membership.objects.filter(organization__kind=Organization.Kind.COURSE_SPACE).count() == 11
    )
    assert Event.objects.filter(organization__kind=Organization.Kind.COURSE_SPACE).count() == 1

    # A re-seed reopens a session that was used: the picker is single-use, and the old signature
    # belongs to a response that has already been sent.
    DeepLinkSession.objects.update(consumed_at=timezone.now(), signed_jwt="stale-jwt")
    call_command("engage_seed_demo")
    session = DeepLinkSession.objects.get(id=DEMO_DEEP_LINK_SESSION_ID)
    assert session.consumed_at is None
    assert session.signed_jwt == ""


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_engage_seed_demo_flush_survives_a_picker_selection() -> None:
    """A flush after the picker linked the demo context to a club and an event still succeeds."""
    call_command("engage_seed_demo", flush=True)
    session = DeepLinkSession.objects.get(id=DEMO_DEEP_LINK_SESSION_ID)
    assert session.context is not None
    robotics = Organization.objects.get(slug="robotics-society")
    rover = Event.objects.get(organization=robotics, title="Autonomous Rover Showcase")
    ContextOrganization.objects.create(
        context=session.context, organization=robotics, created_by=session.user
    )
    ContextEvent.objects.create(context=session.context, event=rover, created_by=session.user)

    call_command("engage_seed_demo", flush=True)

    assert Organization.objects.filter(slug="robotics-society").exists()
    assert not ContextEvent.objects.exists()
    assert not ContextOrganization.objects.exists()
    assert DeepLinkSession.objects.count() == 1


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_engage_seed_demo_flush_removes_demo_created_clubs_and_keeps_real_data() -> None:
    """A club that a demo user created through the service layer no longer blocks the flush.

    The demo-made club with its event, registration, membership and program goes with the demo
    users. A real club and everything real users own in it, plus a real calendar token, survive.
    """
    call_command("engage_seed_demo", flush=True)
    admin = User.objects.get(email="admin@campus.edu")
    learner = User.objects.get(email="learner@campus.edu")
    starts = timezone.now() + timedelta(days=4)

    demo_club = create_organization(admin, slug="chess-club", name="Chess Club")
    Membership.objects.create(
        organization=demo_club,
        user=learner,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )
    demo_event = Event.objects.create(
        organization=demo_club,
        creator=admin,
        title="Blitz Night",
        starts_at=starts,
        ends_at=starts + timedelta(hours=2),
        status=Event.Status.PUBLISHED,
    )
    demo_registration = Registration.objects.create(event=demo_event, user=learner)
    demo_program = Program.objects.create(name="Demo Track", created_by=admin)

    real_staff = User.objects.create_user(
        email="dean@uni.example", display_name="Dana Dean", is_staff=True
    )
    student = User.objects.create_user(email="sam@uni.example", display_name="Sam Real")
    real_club = create_organization(real_staff, slug="real-club", name="Real Club")
    Membership.objects.create(
        organization=real_club,
        user=student,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )
    real_event = Event.objects.create(
        organization=real_club,
        creator=real_staff,
        title="Real Meetup",
        starts_at=starts,
        ends_at=starts + timedelta(hours=2),
        status=Event.Status.PUBLISHED,
    )
    real_registration = Registration.objects.create(event=real_event, user=student)
    real_attendance = Attendance.objects.create(
        registration=real_registration, checked_in_at=starts, checked_in_by=real_staff
    )
    _, real_token = rotate_calendar_feed_token(student)

    call_command("engage_seed_demo", flush=True)

    assert not Organization.objects.filter(pk=demo_club.pk).exists()
    assert not Event.objects.filter(pk=demo_event.pk).exists()
    assert not Registration.objects.filter(pk=demo_registration.pk).exists()
    assert not Program.objects.filter(pk=demo_program.pk).exists()
    assert not User.objects.filter(pk=admin.pk).exists()
    assert not User.objects.filter(pk=learner.pk).exists()

    assert Organization.objects.filter(pk=real_club.pk).exists()
    assert Membership.objects.filter(
        organization=real_club, user=student, state=Membership.State.ACTIVE
    ).exists()
    assert Event.objects.filter(pk=real_event.pk).exists()
    assert Registration.objects.filter(pk=real_registration.pk).exists()
    assert Attendance.objects.filter(pk=real_attendance.pk).exists()
    assert User.objects.filter(pk=real_staff.pk).exists()
    assert User.objects.filter(pk=student.pk).exists()
    assert CalendarFeedToken.objects.filter(pk=real_token.pk, revoked_at__isnull=True).exists()


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_engage_seed_demo_flush_refuses_when_a_real_user_joined_a_demo_club() -> None:
    """A real member of a demo-created club stops the flush before anything is deleted."""
    call_command("engage_seed_demo", flush=True)
    admin = User.objects.get(email="admin@campus.edu")
    demo_club = create_organization(admin, slug="chess-club", name="Chess Club")
    student = User.objects.create_user(email="sam@uni.example", display_name="Sam Real")
    membership = Membership.objects.create(
        organization=demo_club,
        user=student,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )
    learner = User.objects.get(email="learner@campus.edu")
    rover_registration = Registration.objects.get(
        event__title="Autonomous Rover Showcase", user=learner
    )
    robotics_events = Event.objects.filter(organization__slug="robotics-society").count()

    with pytest.raises(CommandError, match="Flush refused"):
        call_command("engage_seed_demo", flush=True)

    assert Organization.objects.filter(pk=demo_club.pk).exists()
    assert Membership.objects.filter(pk=membership.pk).exists()
    assert User.objects.filter(pk=admin.pk).exists()
    assert User.objects.filter(pk=student.pk).exists()
    # The flush deletes these before it reaches the club, so they show the rollback.
    assert Registration.objects.filter(pk=rover_registration.pk).exists()
    assert Event.objects.filter(organization__slug="robotics-society").count() == robotics_events
    assert Course.objects.filter(external_id=DEMO_COURSE_KEY).exists()
    assert DeepLinkSession.objects.filter(id=DEMO_DEEP_LINK_SESSION_ID).exists()


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_engage_seed_demo_flush_removes_course_space_registrations_with_the_course() -> None:
    """A registration on a course space's event goes with the course, as its memberships do.

    The demo connector mirrors the course roster, so the course space is demo data as a whole.
    The registrant's own account is real and survives.
    """
    call_command("engage_seed_demo", flush=True)
    student = User.objects.create_user(email="sam@uni.example", display_name="Sam Real")
    lab = Event.objects.get(organization__kind=Organization.Kind.COURSE_SPACE)
    registration = Registration.objects.create(event=lab, user=student)

    call_command("engage_seed_demo", flush=True)

    assert not Registration.objects.filter(pk=registration.pk).exists()
    assert User.objects.filter(pk=student.pk).exists()
